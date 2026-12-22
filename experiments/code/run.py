"""Starts llama-server for Gemma 4 E2B (answers) and nomic-embed v1.5 (embeddings), packs evidence
per policy, answers every question of its shard, prints one JSON line per answer prefixed with RESULT.
Usage: python3 run.py <items.json> <shard> <nshards>
"""

import hashlib
import json
import os
import math
import re
import subprocess
import sys
import time
import urllib.request

LLAMA = os.environ.get("LLAMA_SERVER", "llama-server")
MODELS = os.environ.get("MODELS", "models")

BUDGET = 1700
POLICIES = ["recent", "hybrid", "shared", "hybrid_order", "oracle"]
SYSTEM = open("system.txt").read().replace("{locale_language}", "English").replace("{max_words}", "80").strip()
USER = open("freeform.txt").read().strip()
READ_HINT = ("Each line starts with the time it was said. Later statements may correct earlier ones: for the current "
             "value use the latest statement; when asked what was first or originally said, use the earliest.")
CUE = {"historical": " first announced originally", "current": " current latest", "never": ""}
HIST = re.compile(r"\b(first|originally|original|initially|at the start|at first|before the change|earlier)\b")
MODEL_TAG = __import__("os").environ.get("MODEL_TAG", "gemma-4-e2b")
STOP = set("a an the of for to is was what which who did does at in on by be first start originally announced give "
           "name named lecturer set it that this and with as".split())  # fmt: skip


def post(port, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})  # fmt: skip
    return json.load(urllib.request.urlopen(req, timeout=600))


def wait(port):
    for _ in range(600):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2)
            return
        except Exception:
            time.sleep(1)
    raise SystemExit(f"server {port} did not start")


def words(s):
    return re.findall(r"[a-z0-9]+", s.lower())


def bm25_ranks(query, segs, limit=50):
    docs = [words(s["text"]) for s in segs]
    n, avg = len(docs), sum(map(len, docs)) / max(1, len(docs))
    df = {}
    for d in docs:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    q = set(words(query))
    sc = []
    for s, d in zip(segs, docs):
        v = 0.0
        for w in q:
            tf = d.count(w)
            if tf:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                v += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        if v > 0:
            sc.append((v, s["id"]))
    sc.sort(key=lambda x: (-x[0], x[1]))
    return {sid: r for r, (_, sid) in enumerate(sc[:limit])}


def main():
    items_path, shard, nshards = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    pols = sys.argv[4].split(",") if len(sys.argv) > 4 else POLICIES
    items = json.load(open(items_path))
    segs = items["segments"]
    subprocess.Popen([LLAMA, "-m", MODELS + "/gemma.gguf", "--port", "8080", "-c", "4096", "-t", "8",
                      "--no-webui", "-np", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    subprocess.Popen([LLAMA, "-m", MODELS + "/nomic.gguf", "--port", "8081", "--embedding", "-c", "2048",
                      "-t", "2", "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    wait(8080)
    wait(8081)

    def embed(text):
        v = post(8081, "/embedding", {"content": text})
        v = v[0]["embedding"] if isinstance(v, list) else v["embedding"]
        v = v[0] if isinstance(v[0], list) else v
        n = math.sqrt(sum(x * x for x in v)) or 1
        return [x / n for x in v]

    def ntok(text):
        return len(post(8080, "/tokenize", {"content": text})["tokens"])

    seg_vec = {s["id"]: embed("search_document: " + s["text"]) for s in segs}
    seg_tok = {s["id"]: ntok(f"[other] {s['text']}\n") for s in segs}
    mm = lambda t: f"{int(t // 60):02d}:{int(t % 60):02d}"  # noqa: E731
    lab_tok = {s["id"]: ntok(f"[{mm(s['start'])}] [other] {s['text']}\n") for s in segs}
    hint_tok = ntok(READ_HINT + "\n\n")
    qvec = {}

    def hybrid(query, snap):
        if query not in qvec:
            qvec[query] = embed("search_query: " + query)
        qv, ranks = qvec[query], bm25_ranks(query, snap)
        sc = [(0.5 * (1 - ranks[s["id"]] / 50) if s["id"] in ranks else 0.0)
              + 0.5 * sum(a * b for a, b in zip(qv, seg_vec[s["id"]])) for s in snap]  # fmt: skip
        return [s["id"] for _, s in sorted(zip(sc, snap), key=lambda x: (-x[0], -x[1]["id"]))]

    def order(q, snap, policy):
        if policy == "recent":
            return [s["id"] for s in reversed(snap)]
        if policy in ("hybrid", "hybrid_labels", "labels_budget", "reserved_plain", "reserved_instr",
                      "hybrid_minus_competitor", "hybrid_minus_distractor"):
            return hybrid(q["question"], snap)
        if policy == "shared":
            return hybrid(q["shared_query"], snap)
        if policy == "shared_intent":  # same author-written query, plus only a temporal cue
            return hybrid(q["shared_query"] + CUE[q["intent"]], snap)
        if policy == "bm25":  # BM25 ranking, unmatched segments newest first
            r = bm25_ranks(q["question"], snap, limit=None)
            return sorted(r, key=r.get) + [s["id"] for s in reversed(snap) if s["id"] not in r]
        if policy == "dense":
            if q["question"] not in qvec:
                qvec[q["question"]] = embed("search_query: " + q["question"])
            qv = qvec[q["question"]]
            sc = [sum(a * b for a, b in zip(qv, seg_vec[s["id"]])) for s in snap]
            return [s["id"] for _, s in sorted(zip(sc, snap), key=lambda x: (-x[0], -x[1]["id"]))]
        if policy in ("hybrid_order", "temporal_inferred"):
            intent = q["intent"]
            if policy == "temporal_inferred":  # deployable: intent from the question's wording, no gold label
                intent = "historical" if HIST.search(q["question"].lower()) else "current"
            base = hybrid(q["question"], snap)
            qw = set(words(q["question"])) - STOP
            hit = [i for i in base if qw & set(words(segs[i]["text"]))]
            hit.sort(key=lambda i: i if intent == "historical" else -i)
            return hit + [i for i in base if i not in hit]
        if policy in ("oracle", "target_oracle", "target_ordinal"):  # pair oracle: both sufficient sets, then fact-free padding (newest filler first)
            have = {s["id"] for s in snap}
            pad = [s["id"] for s in reversed(snap) if s["kind"] == "filler"]
            return [i for i in q["pair_sufficient"] if i in have] + pad

    cache = {}
    mine = [q for k, q in enumerate(items["questions"]) if k % nshards == shard]
    for q in mine:
        snap = [s for s in segs if s["end"] + items["lag"] <= q["t"]]
        for p in pols:
            chosen, used = [], 0
            reserved = ("labels_budget", "reserved_plain", "reserved_instr")
            cost, budget = (lab_tok, BUDGET - hint_tok) if p in reserved else (seg_tok, BUDGET)
            for i in order(q, snap, p):
                if used + cost[i] <= budget:
                    chosen.append(i)
                    used += cost[i]
            chosen.sort()
            text = {i: segs[i]["text"] for i in chosen}
            if p in ("hybrid_minus_competitor", "hybrid_minus_distractor") and q["pair_sufficient"]:
                # Hybrid prompt with one statement replaced by unused filler of nearest length: the competing
                # statement, or the same fact's same-attribute distractor (non-conflicting control)
                spare = [s for s in segs if s["kind"] == "filler" and s["id"] not in text]
                if p == "hybrid_minus_competitor":
                    drop = set(q["pair_sufficient"]) - set(q["sufficient"])
                else:
                    drop = {s["id"] for s in segs if s["kind"] == "distractor" and s["fact"] == int(q["fact"][1:]) - 1}
                for i in drop & set(text):
                    f = min(spare, key=lambda s: abs(seg_tok[s["id"]] - seg_tok[i]))
                    spare.remove(f)
                    text[i] = f["text"]
            if p in ("target_oracle", "target_ordinal"):  # other question's evidence -> unused filler, nearest length
                spare = [s for s in segs if s["kind"] == "filler" and s["id"] not in text]
                drop = set(q["pair_sufficient"]) - set(q["sufficient"])
                if p == "target_ordinal" and q["pair_sufficient"]:  # same ordinal mention as in corrected prompts
                    a, b = q["pair_sufficient"]
                    drop = {b} if q["intent"] == "historical" else {a}
                for i in drop:
                    if i in text and spare:
                        f = min(spare, key=lambda s: abs(seg_tok[s["id"]] - seg_tok[i]))
                        spare.remove(f)
                        text[i] = f["text"]
            if p in ("hybrid_labels", "labels_budget"):  # time labels + one instruction; labels_budget counts them
                window = "\n".join(f"[{mm(segs[i]['start'])}] [other] {text[i]}" for i in chosen) or "(nothing)"
            else:
                window = "\n".join(f"[other] {text[i]}" for i in chosen) or "(nothing)"
            user = (USER.replace("{window}", window).replace("{retrieved}", "(nothing)")
                    .replace("{notes}", "(none)").replace("{question}", q["question"]))
            if p in ("hybrid_labels", "labels_budget", "reserved_instr"):
                hint = READ_HINT if p != "reserved_instr" else READ_HINT.split(": ", 1)[0].split(". ", 1)[1] + ": " + READ_HINT.split(": ", 1)[1]
                user = user.replace("QUESTION:", hint + "\n\nQUESTION:")  # fmt: skip
            key = hashlib.sha256((SYSTEM + user).encode()).hexdigest()
            t0 = time.time()
            if key not in cache:
                r = post(8080, "/v1/chat/completions", {"messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": user}], "temperature": 0, "max_tokens": 160, "seed": 0,
                         "chat_template_kwargs": {"enable_thinking": False}})  # fmt: skip
                cache[key] = (r["choices"][0]["message"]["content"], r["usage"]["prompt_tokens"])
            ans, ptok = cache[key]
            print("RESULT " + json.dumps({"model": MODEL_TAG, "variant": items["variant"], "qid": q["qid"], "policy": p, "chosen": chosen,
                  "evidence_tokens": used, "snapshot_segments": len(snap), "prompt_tokens": ptok, "answer": ans,
                  "seconds": round(time.time() - t0, 2)}), flush=True)  # fmt: skip


if __name__ == "__main__":
    main()
