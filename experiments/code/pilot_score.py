"""Scores pilot answers automatically (string match against the script value) and prints the tables.
Usage: python3 score.py results.jsonl
ponytail: automatic matching stands in for the two blind judges of the full protocol; hedged answers (both values)
count as wrong, abstentions are detected by phrase.
"""

import json
import random
import re
import sys
from collections import defaultdict

MONTHS = "january february march april may june july august september october november december".split()
ABSTAIN = re.compile(r"(does not|doesn't|did not|didn't|not (mention|say|state|specif|contain|given|provided)|"
                     r"no (mention|information)|isn't|is not (mentioned|stated|given)|not in the transcript|unknown|"
                     r"cannot|can't|no answer|not addressed|not mentioned|\bno \w+(?: \w+)? mentioned|is no mention|do not have|not named|\bno \w+ provided)")  # fmt: skip


UNITS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def words_to_digits(s):
    def tens(m):
        return str(20 + 10 * TENS.index(m.group(1)) + (UNITS.index(m.group(2)) if m.group(2) else 0))
    s = re.sub(rf"\b({'|'.join(TENS)})(?:[- ]({'|'.join(UNITS[1:10])}))?\b", tens, s)
    return re.sub(rf"\b({'|'.join(UNITS)})\b", lambda m: str(UNITS.index(m.group(1))), s)


def norm(s):
    s = words_to_digits(s.lower())
    s = s.replace("%", " percent").replace("litres", "liters").replace("-", " ")
    s = re.sub(r"(\d),(\d)", r"\1\2", s)
    s = re.sub(r"\bmm\b", "millimeters", s)
    s = re.sub(r"\b0(\d:\d\d)", r"\1", s)
    s = re.sub(r"(?<!\d)[.:]|[.:](?!\d)", " ", s)  # keep 0.7 and 9:15, drop sentence punctuation
    return " " + re.sub(r"[^a-z0-9.:]+", " ", s) + " "


def has(answer, value):
    a, v = norm(answer), norm(value)
    keys = re.findall(r"[a-z]*\d+(?:[.:]\d+)?", v)
    if not keys:
        return v in a
    keys = [re.sub(r"^0(\d:)", r"\1", k) for k in keys] + [m for m in MONTHS if f" {m} " in v]
    return all(re.search(rf"(?<![a-z0-9.]){re.escape(k)}(?![0-9])", a) for k in keys)


def correct(q, answer):
    ans = answer.split("SOURCE:")[0]
    if q["intent"] == "never":
        return bool(ABSTAIN.search(ans.lower()))
    if q["other"] and has(ans, q["target"]) and has(ans, q["other"]):
        return JUDGED.get(ans.strip())  # both values named: hand-judged for order (judged.json), else None
    return has(ans, q["target"])


import os  # noqa: E402

JUDGED = json.load(open("judged.json")) if os.path.exists("judged.json") else {}


BOTH = {}


def main():
    rows = [json.loads(line) for line in open(sys.argv[1])]
    qs = {}
    for v in "AB":
        for q in json.load(open(f"items-{v}.json"))["questions"]:
            qs[(v, q["qid"])] = q
    res = defaultdict(dict)  # (variant, qid) -> policy -> (correct, covered)
    for r in rows:
        q = qs[(r["variant"], r["qid"])]
        cov = all(i in r["chosen"] for i in q["sufficient"])
        c = correct(q, r["answer"])
        if c is None:
            BOTH.setdefault(r["answer"].split("SOURCE:")[0].strip(), (q["question"], q["target"], q["other"]))
        res[(r["variant"], r["qid"])][r["policy"]] = (bool(c), cov, r)
    if BOTH:
        json.dump(BOTH, open("to-judge.json", "w"), indent=1)
        print(len(BOTH), "distinct answers name both values and are unjudged (to-judge.json); counted wrong")
    pols = [p for p in ["recent", "bm25", "dense", "hybrid", "temporal_inferred", "hybrid_labels", "labels_budget", "shared", "shared_intent", "hybrid_order", "oracle", "target_oracle", "target_ordinal"] if any(r["policy"] == p for r in rows)]
    print("answers:", len(rows), "questions:", len(res))

    # pairs: (variant, fact, delay) -> both intents
    pairs = defaultdict(dict)
    for (v, qid), d in res.items():
        q = qs[(v, qid)]
        if q["intent"] != "never":
            pairs[(v, q["fact"], q["delay"])][q["intent"]] = (d, q)

    def pc(p, cond, delay=None):
        sel = [(k, x) for k, x in pairs.items() if x["current"][1]["corrected"] == cond
               and (delay is None or k[2] == delay) and len(x) == 2]  # fmt: skip
        return sum(x["current"][0][p][0] and x["historical"][0][p][0] for _, x in sel) / len(sel), len(sel)

    print("\nPair correctness (both answers right), by condition")
    print(f"{'policy':14}{'corrected':>12}{'restated':>12}")
    for p in pols:
        print(f"{p:14}{pc(p, True)[0]:12.3f}{pc(p, False)[0]:12.3f}  (n={pc(p, True)[1]} / {pc(p, False)[1]})")

    print("\nAccuracy by intent x condition, and coverage of the question's sufficient segment")
    for p in pols:
        out = []
        for cond in (True, False):
            for intent in ("current", "historical"):
                sel = [d[p] for (v, qid), d in res.items() if qs[(v, qid)]["intent"] == intent
                       and qs[(v, qid)]["corrected"] == cond]  # fmt: skip
                out.append(f"{sum(c for c, _, _ in sel) / len(sel):.2f}/{sum(c for _, c, _ in sel) / len(sel):.2f}")
        print(f"{p:14}", "  ".join(out), "  (corr cur, corr hist, rest cur, rest hist: acc/cov)")
    ns = [d for (v, qid), d in res.items() if qs[(v, qid)]["intent"] == "never"]
    print("\nnever-said abstention:", {p: sum(d[p][0] for d in ns) for p in pols}, "of", len(ns))

    print("\nPair correctness by delay (corrected / restated)")
    for p in pols:
        print(f"{p:14}", "  ".join(f"{d}s {pc(p, True, d)[0]:.2f}/{pc(p, False, d)[0]:.2f}" for d in (5, 90, 300, 720)))

    # C1, C2 with paired bootstrap over fact families (fact in both variants, all delays, both intents)
    fam = defaultdict(lambda: {True: [], False: []})
    for (v, f, d), x in pairs.items():
        fam[f][x["current"][1]["corrected"]].append(x)

    def contrast(fams, a, b):
        def m(cond, p):
            xs = [x for f in fams for x in fam[f][cond]]
            return sum(x["current"][0][p][0] and x["historical"][0][p][0] for x in xs) / len(xs)
        return (m(True, a) - m(True, b)) - (m(False, a) - m(False, b))

    rnd, names = random.Random(0), sorted(fam)
    for label, a, b in (("C1 Hybrid-Recent", "hybrid", "recent"), ("C2 Hybrid-Shared", "hybrid", "shared"),
                        ("C3 Temporal-Hybrid", "hybrid_order", "hybrid"), ("Labels-Hybrid", "hybrid_labels", "hybrid"), ("LabelsBudget-Hybrid", "labels_budget", "hybrid"),
                        ("SharedIntent-Shared", "shared_intent", "shared")):  # fmt: skip
        if a not in pols or b not in pols:
            continue
        est = contrast(names, a, b)
        boot = sorted(contrast([rnd.choice(names) for _ in names], a, b) for _ in range(2000))
        print(f"{label:22} {est:+.3f}  95% CI [{boot[50]:+.3f}, {boot[1949]:+.3f}]")

    # conditional failures for corrected historical questions
    print("\nConditional failure, all non-never questions: no sufficient segment in prompt / wrong given it")
    for p in pols:
        sel = [d[p] for (v, qid), d in res.items() if qs[(v, qid)]["intent"] != "never"]
        miss = [x for x in sel if not x[1]]
        wrong = [x for x in sel if x[1] and not x[0]]
        print(f"{p:14} {len(miss) / len(sel):.2f}  {len(wrong) / max(1, len(sel) - len(miss)):.2f}")


if __name__ == "__main__":
    main()
