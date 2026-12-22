"""Scores the repaired retention study. Usage: python3 score.py results.jsonl judge.jsonl [reader] [when]
Rows: kept store (random averaged over its three seeds). Columns: stored tokens per session, then per stratum
"kept/retrieved/correct" for value and who questions (string match), "supported/correct" for gist (judge), and the
abstention rate for never-said questions.
Value answers naming both values are scored by the role judge (judge.py ROLE).
"""

import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, "../../pilot")
import score as S  # noqa: E402

STRATA = ["corr-cur", "corr-orig", "rest-cur", "rest-orig", "late", "who", "gist", "never"]


LABEL = re.compile(r"\[S\d(?: part \d|\s\d\d:\d\d)?\]")


UNITS = set("meters metres meter kilograms kilogram grams gram milliamps degrees pounds liters litres percent "
            "millimeters centimeters kilometers kilowatts kilowatt watts volts hertz celsius".split())


def match(text, value):
    """Pilot number match on label-stripped text, and every word of the value that is not a unit must appear
    (so "two million" needs "million", "seven hours" needs "hours"; "2.4m" still matches "2.4 meters")."""
    words = [w for w in S.norm(value).split() if w.isalpha() and w not in UNITS]

    def one(line):  # number and words must sit in the same line
        line = LABEL.sub(" ", line)
        t = S.norm(line)
        return S.has(line, value) and all(re.search(rf"\b{w}s?\b", t) for w in words)

    return any(one(line) for line in text.splitlines())


def family(store):
    return re.sub(r"-s\d$", "", store)


def name_hit(text, speaker):
    parts = [p for p in re.sub(r"^(Dr|Prof)\.\s*", "", speaker).split() if len(p) > 2]
    return any(re.search(rf"\b{re.escape(p)}\b", text) for p in parts)


def main():
    rows = [json.loads(line) for line in open(sys.argv[1])]
    jl = [json.loads(line.split(" ", 1)[1]) for line in open(sys.argv[2]) if " " in line]
    reader = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] != "both" else None
    when = sys.argv[4] if len(sys.argv) > 4 else "day"
    items = json.load(open("items.json"))
    qs = {q["qid"]: q for q in items["questions"]}
    sids = list(items["ends"])
    dump = {d["store"]: d["units"] for d in jl if "units" in d}
    judge = {(d["kind"], d["qid"], d["store"], d["reader"]): d["verdict"] for d in jl if "verdict" in d}
    full = dump["full"]
    cell = defaultdict(list)
    size = {}
    for r in rows:
        q = qs[r["qid"]]
        if q["when"] != when or (reader and r["reader"] != reader):
            continue
        fam, st = family(r["store"]), q["stratum"]
        upto = sids[: sids.index(q["session"]) + 1] if q["when"] == "end" else sids
        if r["store"].startswith("rewind"):
            last = max(i for i, u in enumerate(full) if u[0] in upto)
            units = full[r["rewind_from"]: last + 1] if r["rewind_from"] is not None else []
            kept_units = units
        else:
            units = dump[r["store"]]
            kept_units = [u for u in units if u[0] in upto]
        size.setdefault(fam, sum(u[1] for u in kept_units) / len(upto))
        ctx = "\n".join(units[i][2] for i in r["chosen"])
        ans = r["answer"].split("SOURCE:")[0]
        store_text = "\n".join(u[2] for u in kept_units)
        if st == "never":
            cell[(fam, st, "acc")].append(bool(S.ABSTAIN.search(ans.lower())))
            continue
        if st == "gist":
            cell[(fam, st, "sup")].append(judge.get(("support", r["qid"], r["store"], "gemma-4-e2b")))
            cell[(fam, st, "acc")].append(judge.get(("answer", r["qid"], r["store"], r["reader"])))
            continue
        if st == "who":  # kept = the attribution line survives (transcript stores) or the judge finds support (derived)
            ev = items["lines"][q["evidence"][0]]["text"]
            # derived stores (written by a model, wholly or in part) also count when the judge finds the attribution:
            # in the whole session store for kept (judge2 "keep"), in the retrieved context for retrieved ("support")
            der = r["store"].startswith(("summary", "notes", "facts", "mix", "split"))
            kept = der and bool(judge.get(("keep", r["qid"], r["store"], "gemma-4-e2b")))
            sup = der and bool(judge.get(("support", r["qid"], r["store"], "gemma-4-e2b")))
            cell[(fam, st, "kept")].append(ev in store_text or kept)
            cell[(fam, st, "ret")].append(ev in ctx or sup)
            cell[(fam, st, "acc")].append(name_hit(ans, q["target"]))
            continue
        hit = match
        cell[(fam, st, "kept")].append(hit(store_text, q["target"]))
        cell[(fam, st, "ret")].append(hit(ctx, q["target"]))
        ok = hit(ans, q["target"])
        if ok and q["other"] and match(ans, q["other"]):  # both values named: the role judge decides
            ok = bool(judge.get(("role", r["qid"], r["store"], r["reader"])))
        cell[(fam, st, "acc")].append(ok)

    def m(key):
        v = [x for x in cell.get(key, []) if x is not None]
        return f"{sum(v) / len(v):.2f}" if v else "  - "

    if os.environ.get("RAW"):  # exact counts per cell, for tables that pool strata: [fam, stratum, measure, yes, n]
        json.dump([[*k, sum(x for x in v if x is not None), sum(x is not None for x in v)] for k, v in cell.items()],
                  open(os.environ["RAW"], "w"))  # fmt: skip
    print(f"reader={reader or 'both'} when={when}; value/who cells kept/retrieved/correct, gist supported/correct")
    print(f"{'store':20s} {'tok/sess':>8s} | " + " | ".join(f"{s:^14s}" for s in STRATA))
    for fam in sorted(size, key=lambda f: (f.split("-")[0], int(f.split("-")[1]) if "-" in f else 0, f)):
        out = []
        for s in STRATA:
            if s == "never":
                out.append(f"{m((fam, s, 'acc')):^14s}")
            elif s == "gist":
                out.append(f"{m((fam, s, 'sup'))}/{m((fam, s, 'acc'))}".center(14))
            else:
                out.append(f"{m((fam, s, 'kept'))}/{m((fam, s, 'ret'))}/{m((fam, s, 'acc'))}")
        print(f"{fam:20s} {size[fam]:8.0f} | " + " | ".join(out))


if __name__ == "__main__":
    main()
