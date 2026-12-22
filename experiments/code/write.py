"""Stage A: the writer model turns each session into summaries and notes under a hard token cap.
Usage: MODEL_TAG=... python3 write.py <shard> <nshards>   -> STORE lines {writer, form, budget, session, units:[...]}
Budgets are per session and counted in the Gemma tokenizer (port 8081 serves Gemma only for counting), so every
writer is held to the same storage unit. Each 5-min chunk gets B/6 tokens; text past the cap is cut at a unit boundary.
"""

import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run as R  # noqa: E402
from answer import load_items  # noqa: E402

BUDGETS = [int(b) for b in os.environ.get("BUDGETS", "280,560,1400").split(",")]
FILL = os.environ.get("FILL") == "1"  # tell the writer to use its allowance; forms get an "F" suffix
CHUNK = 300.0
PROMPTS = {
    "summary": "Summarize this part of a conversation you overheard so the listener can answer questions about it "
               "later. Write at most {w} words of plain prose.\n\nTRANSCRIPT:\n{t}",
    "notes": "Write notes on this part of a conversation you overheard so the listener can answer questions about it "
             "later. One short line per note, at most {w} words in total.\n\nTRANSCRIPT:\n{t}",
    "facts": "Write notes on this conversation you overheard so the listener can answer questions about it later. "
             "One short line per note. Keep every number, date, name, place and value exactly as said; when a value is "
             "corrected or changed, keep both and say which is the current one; say who proposed or claimed what. "
             "At most {w} words in total.\n\nTRANSCRIPT:\n{t}",
}  # fmt: skip


def units(form, text):
    if form in ("notes", "facts"):
        return [u.strip(" -*\t") for u in text.splitlines() if u.strip(" -*\t")]
    return [u for u in re.split(r"(?<=[.!?])\s+", text.replace("\n", " ").strip()) if u]


def main():
    shard, nshards = int(sys.argv[1]), int(sys.argv[2])
    tag = os.environ["MODEL_TAG"]
    subprocess.Popen([R.LLAMA, "-m", R.MODELS + "/gemma.gguf", "--port", "8080", "-c", "16384", "-t", "8",
                      "--no-webui", "-np", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    subprocess.Popen([R.LLAMA, "-m", R.MODELS + "/count.gguf", "--port", "8081", "-c", "2048", "-t", "2",
                      "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    R.wait(8080)
    R.wait(8081)
    ntok = lambda s: len(R.post(8081, "/tokenize", {"content": s})["tokens"])  # noqa: E731
    items = load_items()
    scope = os.environ.get("SCOPE", "chunk")  # chunk: six B/6 allowances; session: one call, one B allowance
    forms = os.environ.get("FORMS", "summary,notes").split(",")
    jobs = [(f, b, s) for f in forms for b in BUDGETS for s in items["ends"]]
    for k, (form, b, sid) in enumerate(jobs):
        if k % nshards != shard:
            continue
        ls = [l for l in items["lines"] if l["session"] == sid]
        t0, out = ls[0]["start"], []
        for c in range(6 if scope == "chunk" else 1):
            chunk = [l for l in ls if c * CHUNK <= l["start"] - t0 < (c + 1) * CHUNK or (c == 5 and l["start"] - t0 >= 6 * CHUNK)]
            if scope == "session":
                chunk = ls
            if not chunk:
                continue
            cap = b // 6 if scope == "chunk" else b
            text = "\n".join(f"{l['speaker']}: {l['text']}" for l in chunk)
            r = R.post(8080, "/v1/chat/completions", {"messages": [{"role": "user", "content": PROMPTS[form].format(
                w=int(cap * 0.7), t=text) + (f"\n\nUse close to {int(cap * 0.7)} words: the space is reserved for these "
                "notes, so fill it with more detail rather than stopping early." if FILL else "")}], "temperature": 0, "max_tokens": int(cap * 1.5), "seed": 0,
                "chat_template_kwargs": {"enable_thinking": False}})  # fmt: skip
            used = 0
            for u in units(form, r["choices"][0]["message"]["content"]):
                line = f"[{sid} part {c + 1}] {u}" if scope == "chunk" else f"[{sid}] {u}"
                n = ntok(line + "\n")
                if used + n > cap:
                    break
                out.append(line)
                used += n
        print("STORE " + json.dumps({"writer": tag, "form": form + ("S" if scope == "session" else "") + ("F" if FILL else ""), "budget": b, "session": sid, "units": out,
              "tokens": ntok("\n".join(out) + "\n")}), flush=True)  # fmt: skip


if __name__ == "__main__":
    main()
