# Experiments for the DESIRES 2027 abstract

This folder holds the data, code and logs behind every experimental number in Sections 3 and 4 of the DESIRES 2027 extended abstract. The script `verify.py` recomputes each number from these files, writes `report.json`, and exits with status 1 if any number differs from the paper.

```bash
python3 verify.py
```

It needs Python 3.9 or later and nothing outside the standard library. The last run printed `all paper numbers match`.

## The study in Section 3

We ran the transcripts of one scripted day through the assistant's search and language model. The day has four sessions (a project meeting, a university lecture, a volunteer planning call and a doctoral seminar) with 1,164 transcript turns. After the day, the assistant answered 108 questions about specific values such as dates, 27 per session.

Each condition decides what every session keeps. Search then fills 1,700 tokens per question from what was kept, and a model answers. An answer counts as correct if it states the asked value and does not also state the other value of the same fact. For every condition, E4B read exactly the text that search had retrieved for E2B (432 of 432 contexts are identical).

| What each session keeps | E2B | E4B |
|---|---|---|
| Full transcript, no budget | 95 of 108 (88%) | 101 of 108 (94%) |
| One summary written by E2B, at most 1,400 tokens | 9 of 108 (8%) | 8 of 108 (7%) |
| Turns with the most numbers, dates and names, up to 1,400 tokens | 73 of 108 (68%) | 80 of 108 (74%) |
| The same turns, up to 280 tokens | 34 of 108 (31%) | 36 of 108 (33%) |

The paper's other claims about this study are based on the same table:

- "The larger model made a difference of at most six percentage points." E4B minus E2B is +5.6, -0.9, +6.5 and +1.9 points. The largest difference is 7 questions out of 108, which rounds to six points.
- "E2B with the full transcripts even outperformed E4B with selected turns (88% vs. 74%)." E2B with the full transcript answered 24 questions that E4B with selected turns missed. The reverse happened for 9 questions.
- "The summaries in our tests lost most specific values." The asked value appears in its session's summary for 9 of the 108 questions. The four summaries are 508, 739, 812 and 808 tokens long, 717 on average.

## The encrypted search in Section 4

`code/he_search.py` encrypts 1,164 embeddings of 768 dimensions with CKKS (TenSEAL) and times a server that ranks them against a question. `code/dl_search.py` times the alternative, where the phone downloads the index encrypted with AES-GCM, decrypts it and ranks locally.

| Measurement | Value | Log |
|---|---|---|
| Ranking without encryption | under 1 ms | `logs/he_search.jsonl` |
| Ranking the encrypted index, plaintext question | 0.636 s | same |
| Ranking the encrypted index, encrypted question | 2.442 s | same |
| Index size without and with encryption | 3.4 MiB and 244.8 MiB | same |
| Downloaded encrypted index | 3.58 MB | `logs/dl_search_run2.jsonl` |
| Decrypting and ranking it locally | 1.1 ms plus 0.1 ms | same |

## Notes on the measurements

1. The encrypted-search runs use random unit vectors with the same count and dimension as the day's turn embeddings. Timing does not depend on the values, and `he_search.py` checks the decrypted scores against numpy.
2. `he_search.py` reports sizes in MiB and `dl_search.py` reports them in MB. The unencrypted index is 3.4 MiB (3.6 MB), and the encrypted index is 244.8 MiB (256.7 MB).
3. An earlier run of `dl_search.py` (`logs/dl_search_run1.jsonl`) measured 99 ms for the local ranking step at 1,164 units. The rerun measured 0.1 ms, and the paper uses the rerun. Both runs report the median of 50 repetitions.
4. The selected turns are chosen for containing numbers, dates and names, and the questions ask about exactly such values. The 68% and 74% therefore favor this policy. The comparison between summaries and the full transcript involves no such selection.

## What is in the folder

- `data/items.json` holds the 1,164 transcript turns, the session end times and all questions with their target values.
- `data/answers.jsonl` holds the 864 answers used above, one row per question, condition and model. Each row holds the question ID, the condition, the model, the retrieved turns and the answer.
- `data/summaries.jsonl` holds the four summaries that E2B wrote.
- `code/` holds the scripts that produced the data. `write.py` writes the summaries, `answer.py` builds the selected turns, runs search and asks the models, `score.py` and `pilot_score.py` hold the matching rule, and `models.json` lists the download URL and SHA-256 of every model and of llama.cpp. The scripts find `llama-server` and the models through the `LLAMA_SERVER` and `MODELS` environment variables.
- `logs/` holds the result lines of the two encrypted-search scripts.
- `report.json` is written by `verify.py` and lists every number above with its source.
