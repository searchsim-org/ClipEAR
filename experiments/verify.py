"""Recomputes every experimental number in the DESIRES 2027 abstract from the files in this folder,
writes report.json, and exits with status 1 if a number differs from the paper.
Usage: python3 verify.py   (Python 3.9+, standard library only)
"""

import glob
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


load("score", "code/pilot_score.py")  # code/score.py imports the pilot scorer as "score"
V = load("v2score", "code/score.py")

items = json.load(open("data/items.json"))
qs = {q["qid"]: q for q in items["questions"]}
VALUE = ("corr-cur", "corr-orig", "rest-cur", "rest-orig", "late")
value_qs = [q for q in items["questions"] if q["stratum"] in VALUE and q["when"] == "day"]
answers = [json.loads(line) for line in open("data/answers.jsonl")]
summaries = [json.loads(line) for line in open("data/summaries.jsonl")]
failures = []


def check(what, got, want):
    if got != want:
        failures.append(f"{what}: got {got}, paper says {want}")


def correct(r):
    """The paper's rule: the answer states the asked value and does not also state the other value of that fact."""
    q, a = qs[r["qid"]], r["answer"].split("SOURCE:")[0]
    return V.match(a, q["target"]) and not (q["other"] and V.match(a, q["other"]))


# Setup: one scripted day of four sessions, 1,164 transcript turns, 108 questions about specific values.
setup = {
    "sessions": len(items["ends"]),
    "transcript_turns": len(items["lines"]),
    "value_questions_end_of_day": len(value_qs),
    "questions_per_session": {s: sum(q["qid"].startswith(s) for q in value_qs) for s in sorted(items["ends"])},
}
check("sessions", setup["sessions"], 4)
check("transcript turns", setup["transcript_turns"], 1164)
check("questions", setup["value_questions_end_of_day"], 108)

# Accuracy per condition and reader.
CONDITIONS = [
    ("full", "full transcript, no budget"),
    ("summaryS-1400-gemma", "one summary per session written by Gemma 4 E2B, at most 1,400 tokens"),
    ("specific-1400", "transcript turns with the most numbers, dates and names, up to 1,400 tokens per session"),
    ("specific-280", "transcript turns with the most numbers, dates and names, up to 280 tokens per session"),
]
READERS = {"gemma-4-e2b": "E2B", "gemma-4-e4b": "E4B"}
PAPER = {  # percentages as printed in Section 3
    ("full", "gemma-4-e2b"): 88, ("full", "gemma-4-e4b"): 94,
    ("summaryS-1400-gemma", "gemma-4-e2b"): 8, ("summaryS-1400-gemma", "gemma-4-e4b"): 7,
    ("specific-1400", "gemma-4-e2b"): 68, ("specific-1400", "gemma-4-e4b"): 74,
    ("specific-280", "gemma-4-e2b"): 31, ("specific-280", "gemma-4-e4b"): 33,
}  # fmt: skip
by = {(r["store"], r["reader"], r["qid"]): r for r in answers}
cells = []
for store, desc in CONDITIONS:
    for reader, short in READERS.items():
        rows = [by[(store, reader, q["qid"])] for q in value_qs]
        n_ok = sum(correct(r) for r in rows)
        pct = round(100 * n_ok / len(rows))
        check(f"{short} on {store}", pct, PAPER[(store, reader)])
        cells.append({"store": store, "condition": desc, "reader": reader, "n": len(rows), "correct": n_ok,
                      "accuracy": round(n_ok / len(rows), 4), "paper_percent": PAPER[(store, reader)],
                      "source": "data/answers.jsonl"})  # fmt: skip

# E4B read exactly the text that search had retrieved for E2B.
same = sum(by[(s, "gemma-4-e4b", q["qid"])]["chosen"] == by[(s, "gemma-4-e2b", q["qid"])]["chosen"]
           for s, _ in CONDITIONS for q in value_qs)  # fmt: skip
check("E4B contexts identical to E2B contexts", same, 4 * len(value_qs))

# "The larger model made a difference of at most six percentage points."
acc = {(c["store"], c["reader"]): c["correct"] for c in cells}
diffs = {s: round(100 * (acc[(s, "gemma-4-e4b")] - acc[(s, "gemma-4-e2b")]) / len(value_qs), 1) for s, _ in CONDITIONS}
check("largest E4B minus E2B difference, rounded", round(max(abs(d) for d in diffs.values())), 6)

# "E2B with the full transcripts even outperformed E4B with selected turns (88% vs. 74%)."
a, b = acc[("full", "gemma-4-e2b")], acc[("specific-1400", "gemma-4-e4b")]
e2b_full, e4b_sel = {q["qid"]: correct(by[("full", "gemma-4-e2b", q["qid"])]) for q in value_qs}, {
    q["qid"]: correct(by[("specific-1400", "gemma-4-e4b", q["qid"])]) for q in value_qs}
only_a = sum(e2b_full[k] and not e4b_sel[k] for k in e2b_full)
only_b = sum(e4b_sel[k] and not e2b_full[k] for k in e2b_full)
check("E2B full beats E4B selected turns", a > b, True)

# Summaries: written within 1,400 tokens, and most specific values are missing from them.
text = {r["session"]: "\n".join(r["units"]) for r in summaries}
kept = sum(V.match(text[q["qid"][:2]], q["target"]) for q in value_qs)
summary = {"writer": "gemma-4-e2b", "budget_tokens": 1400,
           "tokens_per_session": {r["session"]: r["tokens"] for r in summaries},
           "mean_tokens": round(sum(r["tokens"] for r in summaries) / len(summaries)),
           "values_present_in_summary": kept, "values_asked": len(value_qs)}  # fmt: skip
check("summaries within budget", all(r["tokens"] <= 1400 for r in summaries), True)
check("summaries lost most values", kept < len(value_qs) / 2, True)


# Section 4: cost of ranking an encrypted index (CKKS, TenSEAL) and of downloading it instead.
def results(path):
    return [json.loads(line) for line in open(path) if line.strip()]


he = {r["layout"]: r for r in results("logs/he_search.jsonl") if r["units"] == 1164}
dl_first = next(r for r in results("logs/dl_search_run1.jsonl") if r["n"] == 1164)
dl = next(r for r in results("logs/dl_search_run2.jsonl") if r["n"] == 1164)
check("plaintext ranking under 1 ms", he["plaintext"]["query_s"] < 0.001, True)
check("encrypted ranking, plaintext query (s)", round(he["columns"]["query_s"], 2), 0.64)
check("encrypted ranking, encrypted query (s)", round(he["columns-eq"]["query_s"], 1), 2.4)
check("plaintext index size", he["plaintext"]["store_mb"], 3.4)
check("encrypted index size", round(he["columns"]["store_mb"]), 245)
check("downloaded encrypted index size", round(dl["mb"], 1), 3.6)
check("download: decrypt and search about 1 ms", round(1000 * (dl["decrypt_s"] + dl["score_s"])), 1)
encrypted = {
    "units": 1164, "dimensions": 768,
    "server_ranking_s": {"plaintext": he["plaintext"]["query_s"], "encrypted_index_plain_query": he["columns"]["query_s"],
                         "encrypted_index_encrypted_query": he["columns-eq"]["query_s"]},
    "index_size_mib": {"plaintext": he["plaintext"]["store_mb"], "encrypted": he["columns"]["store_mb"]},
    "download": {"encrypted_mb": dl["mb"], "decrypt_s": dl["decrypt_s"], "search_s": dl["score_s"]},
    "download_first_run": {"encrypted_mb": dl_first["mb"], "decrypt_s": dl_first["decrypt_s"], "search_s": dl_first["score_s"]},
}  # fmt: skip

report = {
    "paper": "DESIRES 2027 extended abstract, Sections 3 and 4",
    "setup": setup,
    "models": {"E2B": "gemma-4-E2B-it-Q4_0.gguf", "E4B": "gemma-4-E4B-it-Q4_0.gguf",
               "embeddings": "nomic-embed-text-v1.5.Q8_0.gguf", "runtime": "llama.cpp b11624",
               "pins": "code/models.json lists the download URL and SHA-256 of every model and of llama.cpp"},  # fmt: skip
    "search": "BM25 plus dense retrieval over the kept text, filled to 1,700 tokens per question (code/answer.py)",
    "scoring": "correct if the answer states the asked value and does not also state the other value (code/score.py match)",
    "accuracy": cells,
    "e4b_contexts_identical_to_e2b": f"{same} of {4 * len(value_qs)}",
    "e4b_minus_e2b_points": diffs,
    "e2b_full_vs_e4b_selected_1400": {"e2b_full_correct": a, "e4b_selected_correct": b,
                                      "only_e2b_full_correct": only_a, "only_e4b_selected_correct": only_b},  # fmt: skip
    "summaries": summary,
    "encrypted_search": encrypted,
    "paper_matches": not failures,
    "mismatches": failures,
}
json.dump(report, open("report.json", "w"), indent=2)

for c in cells:
    print(f"{READERS[c['reader']]:4s} {c['store']:20s} {c['correct']:3d}/{c['n']} = {100 * c['accuracy']:5.1f}%  "
          f"(paper {c['paper_percent']}%)")  # fmt: skip
print(f"E4B contexts identical to E2B: {same} of {4 * len(value_qs)}")
print(f"summary values present: {kept} of {len(value_qs)}; mean summary length {summary['mean_tokens']} tokens")
print("all paper numbers match" if not failures else "MISMATCHES:\n  " + "\n  ".join(failures))
sys.exit(1 if failures else 0)
