"""Stage B: build every kept store, retrieve K tokens from it per question, answer with both readers.
Usage: python3 answer.py <shard> <nshards>   (needs items.json, stores.jsonl from stage A, run.py, system/freeform)
Stores (B tokens per session, Gemma tokenizer): rewind (last k*B tokens of the stream after k sessions), random
sentences (3 seeds), specific (query-independent extractive: sentences with the most specifics first), summary and
notes per writer (stage A), full transcript (unbudgeted reference). Every store is searched the same way: hybrid
BM25 + dense over its units, filled to K = 1700 tokens, shown in time order.
Prints RESULT lines {qid, store, reader, chosen, answer}; chosen are unit indices into the store (see stores()).
"""

import gzip
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run as R  # noqa: E402

BUDGETS = [280, 560, 1400]
K = int(os.environ.get("K", "1700"))  # reading budget; the sweep runs 850 and 3400 (3400 needs CTX=8192)
READERS = {"gemma-4-e2b": 8080, "qwen3-1.7b": 8082, "gemma-4-e4b": 8083}  # READERS="a,b" picks; e4b needs MODELS/e4b.gguf
GAP_W = float(os.environ.get("GAP_W", "0"))  # > 0: the laptop store loses the lines that start in [a, a + GAP_W)
GAP_STEP = float(os.environ.get("GAP_STEP", "60"))
GAP_NOTE = os.environ.get("GAP_NOTE", "")  # "1": tell the reader which interval the laptop missed; "2": also ask it to say so
GAP_CTL = os.environ.get("GAP_CTL") == "1"  # control: one window that ends before the question's first stating line
GAP_ASK = " If something said in that interval could change the answer, say so."
SYS = R.SYSTEM + (" The NOTES may say that this device received no audio during an interval. If something said in that"
                  " interval could change the answer, say so." if GAP_NOTE == "3" else "")  # "3": the request in the system prompt
DAYS = ("monday tuesday wednesday thursday friday saturday sunday january february march april june july august "
        "september october november december").split()


CUES = re.compile(r"\b(i suggest|i propose|i'd propose|i would|we should|let's|let us|i think|my view|i'd argue|"
                  r"i recommend|my proposal|what if we|i'd rather|i want us)\b", re.I)


def specifics(text):  # numbers, weekdays and months, and capitalized words not starting a sentence
    w = text.split()
    caps = sum(1 for k, x in enumerate(w) if k and x[:1].isupper() and not w[k - 1].endswith((".", "!", "?")))
    return len(re.findall(r"\d+", text)) + sum(x.lower().strip(".,;:!?") in DAYS for x in w) + caps


def load_items():
    p = os.environ.get("ITEMS", "items.json")  # the ELITR check passes items-elitr.json.gz
    return json.load(gzip.open(p, "rt") if p.endswith(".gz") else open(p))


def mmss(t):
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def stores(items, ntok):
    """name -> list of units {text, session, end}; capped stores keep at most B tokens per session."""
    lines, sids = items["lines"], list(items["ends"])
    t0 = {s: min(l["start"] for l in lines if l["session"] == s) for s in sids}
    tline = [{"text": f"[{l['session']} {mmss(l['start'] - t0[l['session']])}] {l['speaker']}: {l['text']}",
              "session": l["session"], "end": l["start"] + 0.4 * len(l["text"].split()) + 0.3} for l in lines]  # fmt: skip
    for u in tline:
        u["tok"] = ntok(u["text"] + "\n")
    out = {"full": tline}

    def cap(units, b):  # keep units in the given order while they fit, return in spoken order
        keep, used = [], 0
        for u in units:
            if used + u["tok"] <= b:
                keep.append(u)
                used += u["tok"]
        return sorted(keep, key=lambda u: u["end"])

    for b in BUDGETS:
        out[f"rewind-{b}"] = ("rewind", b)  # built per question time
        for seed in (1, 2, 3):
            st = []
            for s in sids:
                us = [u for u in tline if u["session"] == s]
                random.Random(seed * 1000 + b).shuffle(us)
                st += cap(us, b)
            out[f"random-{b}-s{seed}"] = st
        st = []
        for s in sids:
            us = [u for u in tline if u["session"] == s]
            st += cap(sorted(us, key=lambda u: -specifics(u["text"].split("] ", 1)[1].split(": ", 1)[1])), b)
        out[f"specific-{b}"] = st
        st = []
        for s in sids:  # attribution-aware: proposal and claim cues count like two specifics
            us = [u for u in tline if u["session"] == s]
            body = lambda u: u["text"].split("] ", 1)[1].split(": ", 1)[1]  # noqa: E731
            st += cap(sorted(us, key=lambda u: -(specifics(body(u)) + 2 * len(CUES.findall(body(u))))), b)
        out[f"specwho-{b}"] = st
    sp = os.environ.get("STORES", "stores.jsonl")
    for line in gzip.open(sp, "rt") if sp.endswith(".gz") else open(sp):
        r = json.loads(line)
        name = f"{r['form']}-{r['budget']}-{r['writer'].split('-')[0]}"
        end = items["ends"][r["session"]]
        out.setdefault(name, []).extend({"text": u, "session": r["session"], "end": end, "tok": ntok(u + "\n")}
                                        for u in r["units"])  # fmt: skip
    for w in ("gemma", "qwen3"):  # mixed store: a 280-token summary plus specific sentences for the rest of B
        if f"summary-280-{w}" not in out:  # a run without this writer's chunk summaries
            continue
        for b in (560, 1400):
            st = []
            for s in sids:
                summ = [u for u in out[f"summary-280-{w}"] if u["session"] == s]
                us = [u for u in tline if u["session"] == s]
                spec = cap(sorted(us, key=lambda u: -specifics(u["text"].split("] ", 1)[1].split(": ", 1)[1])),
                           b - sum(u["tok"] for u in summ))  # fmt: skip
                st += sorted(spec + summ, key=lambda u: u["end"])
            out[f"mix-{b}-{w}"] = st
    for w in ("gemma", "qwen3"):  # split store: whole-session notes at 560 + attribution-aware extraction to 1,400
        if f"notesS-560-{w}" not in out:
            continue
        st = []
        for s in sids:
            notes = [u for u in out[f"notesS-560-{w}"] if u["session"] == s]
            us = [u for u in tline if u["session"] == s]
            body = lambda u: u["text"].split("] ", 1)[1].split(": ", 1)[1]  # noqa: E731
            ext = cap(sorted(us, key=lambda u: -(specifics(body(u)) + 2 * len(CUES.findall(body(u))))),
                      1400 - sum(u["tok"] for u in notes))  # fmt: skip
            st += sorted(ext + notes, key=lambda u: u["end"])
        out[f"split-1400-{w}"] = st
    only = tuple(os.environ.get("ONLY", "").split(",")) if os.environ.get("ONLY") else None  # comma-separated prefixes
    return {k: v for k, v in out.items() if not only or k.startswith(only) or k == "full"}


def main():
    shard, nshards = int(sys.argv[1]), int(sys.argv[2])
    want = os.environ.get("READERS", "gemma-4-e2b,qwen3-1.7b").split(",")
    readers = {r: p for r, p in READERS.items() if r in want}
    files = {8080: R.MODELS + "/gemma.gguf", 8082: R.MODELS + "/qwen.gguf", 8083: R.MODELS + "/e4b.gguf"}
    ports = sorted({8080} | set(readers.values()))  # Gemma E2B always runs: its tokenizer counts every budget
    for port in ports:
        model = files[port]
        subprocess.Popen([R.LLAMA, "-m", model, "--port", str(port), "-c", os.environ.get("CTX", "4096"), "-t", "4",
                          "--no-webui", "-np", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    subprocess.Popen([R.LLAMA, "-m", R.MODELS + "/nomic.gguf", "--port", "8081", "--embedding", "-c", "2048",
                      "-t", "2", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    for p in ports + [8081]:
        R.wait(p)
    ntok = lambda s: len(R.post(8080, "/tokenize", {"content": s})["tokens"])  # noqa: E731

    def embed(text):
        v = R.post(8081, "/embedding", {"content": text})
        v = v[0]["embedding"] if isinstance(v, list) else v["embedding"]
        v = v[0] if isinstance(v[0], list) else v
        n = math.sqrt(sum(x * x for x in v)) or 1
        return [x / n for x in v]

    items = load_items()
    st = stores(items, ntok)
    sids = list(items["ends"])
    vec = {}
    qs = [q for q in items["questions"] if q["when"] == os.environ.get("WHEN", q["when"])]  # WHEN=day: day questions only
    qs = [q for q in qs if q["stratum"] in os.environ.get("STRATA", q["stratum"]).split(",")]  # STRATA=corr-cur: one stratum
    mine = [q for k, q in enumerate(qs) if k % nshards == shard]
    cache = {}
    note = {}
    t0 = {s: min(ln["start"] for ln in items["lines"] if ln["session"] == s) for s in sids}

    def label(t):  # day seconds -> "S1 04:10", as the transcript lines are stamped
        s = next((s for s in sids if t <= items["ends"][s]), sids[-1])
        return f"{s} {mmss(max(0.0, t - t0[s]))}"

    for q in mine:
        upto = sids[: sids.index(q["session"]) + 1] if q["when"] == "end" else sids
        qv = embed("search_query: " + q["question"])
        todo = st.items()
        if GAP_W:  # disconnection: only windows that hide an answering line change the laptop's store
            start = {ln["id"]: ln["start"] for ln in items["lines"]}
            value = q["stratum"] in ("corr-cur", "corr-orig", "rest-cur", "rest-orig", "late")
            ev = [start[i] for i in q.get("evidence") or []] if value else []
            tag = {"": "", "1": "note", "2": "ask", "3": "sys"}[GAP_NOTE]

            def window(a, kind):
                name = f"gap{kind}{int(GAP_W)}-{int(a)}"
                if GAP_NOTE:  # the laptop's record of its own outage, in the transcript's time format
                    note[name] = (f"This device received no audio from {label(a)} to {label(a + GAP_W)}, "
                                  "so its transcript has nothing said in that interval."
                                  + (GAP_ASK if GAP_NOTE == "2" else ""))  # fmt: skip
                return name, [u for u, ln in zip(st["full"], items["lines"]) if not a <= ln["start"] < a + GAP_W]

            starts = [k * GAP_STEP for k in range(int((max(items["ends"].values()) - GAP_W) / GAP_STEP) + 1)]
            todo = [window(a, tag) for a in starts if any(a <= t < a + GAP_W for t in ev)]
            before = [a for a in starts if ev and a + GAP_W <= min(ev)]
            if GAP_CTL and before:  # nothing about this fact was missed, so a hedge here is a false alarm
                todo.append(window(before[-1], tag + "ctl"))
        for name, units in todo:
            if not GAP_W and os.environ.get("ONLY") and not name.startswith(tuple(os.environ["ONLY"].split(","))):
                continue  # "full" stays in st for the judge's dump, but is not answered again
            if isinstance(units, tuple):  # rewind: the last k*B tokens of the stream at question time
                b = units[1] * len(upto)
                units, used = [], 0
                for u in reversed([u for u in st["full"] if u["session"] in upto]):
                    if used + u["tok"] > b:
                        break
                    units.insert(0, u)
                    used += u["tok"]
                idx = list(range(len(units)))
            else:
                idx = [i for i, u in enumerate(units) if u["session"] in upto]
            if sum(units[i]["tok"] for i in idx) <= K:
                chosen = idx
            else:
                pool = [{"id": i, "text": units[i]["text"]} for i in idx]
                ranks = R.bm25_ranks(q["question"], pool)
                for i in idx:
                    if units[i]["text"] not in vec:
                        vec[units[i]["text"]] = embed("search_document: " + units[i]["text"])
                sc = {i: (0.5 * (1 - ranks[i] / 50) if i in ranks else 0.0)
                      + 0.5 * sum(a * b for a, b in zip(qv, vec[units[i]["text"]])) for i in idx}  # fmt: skip
                chosen, used = [], 0
                for i in sorted(idx, key=lambda i: (-sc[i], -i)):
                    if used + units[i]["tok"] <= K:
                        chosen.append(i)
                        used += units[i]["tok"]
                chosen.sort()
            ctx = "\n".join(units[i]["text"] for i in chosen) or "(nothing)"
            # every store goes in the same field, so the prompt differs only in the kept text
            user = (R.USER.replace("{window}", ctx).replace("{retrieved}", "(nothing)").replace("{notes}", note.get(name, "(none)"))
                    .replace("{question}", q["question"]))  # fmt: skip
            for reader, port in readers.items():
                key = hashlib.sha256((reader + SYS + user).encode()).hexdigest()
                if key not in cache:
                    r = R.post(port, "/v1/chat/completions", {"messages": [{"role": "system", "content": SYS},
                               {"role": "user", "content": user}], "temperature": 0, "max_tokens": 160, "seed": 0,
                               "chat_template_kwargs": {"enable_thinking": False}})  # fmt: skip
                    cache[key] = r["choices"][0]["message"]["content"]
                rec = {"qid": q["qid"], "store": name, "reader": reader, "chosen": chosen, "answer": cache[key], "k": K}
                if name.startswith("rewind"):
                    rec["rewind_from"] = st["full"].index(units[0]) if units else None
                print("RESULT " + json.dumps(rec), flush=True)


if __name__ == "__main__":
    main()
