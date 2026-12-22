"""Download-and-decrypt baseline for the encrypted search of the agenda (on 2 CPU cores).
The phone fetches the whole embedding index encrypted with AES-256-GCM, decrypts it and scores it in plaintext,
so the server learns only that the index was read. Prints RESULT lines {n, mb, decrypt_s, score_s} (median of 50 runs).
Usage: python3 dl_search.py"""
import json
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
os.environ.setdefault("OMP_NUM_THREADS", "2")
import statistics
import time

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

rng = np.random.default_rng(0)
key = AESGCM.generate_key(bit_length=256)
for n in (1164, 3907, 20000):
    emb = rng.standard_normal((n, 768), dtype=np.float32)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    nonce = os.urandom(12)
    blob = AESGCM(key).encrypt(nonce, emb.tobytes(), None)
    q = emb[0]
    dec, sco = [], []
    for _ in range(50):
        t = time.perf_counter()
        plain = np.frombuffer(AESGCM(key).decrypt(nonce, blob, None), dtype=np.float32).reshape(n, 768)
        t1 = time.perf_counter()
        top = np.argsort(-(plain @ q))[:50]
        t2 = time.perf_counter()
        assert top[0] == 0
        dec.append(t1 - t)
        sco.append(t2 - t1)
    print("RESULT " + json.dumps({"n": n, "mb": round(len(blob) / 1e6, 2), "decrypt_s": round(statistics.median(dec), 4),
                                  "score_s": round(statistics.median(sco), 4)}), flush=True)
