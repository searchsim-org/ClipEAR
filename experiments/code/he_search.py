"""Cost of searching an encrypted store with CKKS homomorphic encryption (TenSEAL), on one CPU core.

A home server holds the embedding of every stored unit (nomic-embed-text v1.5, 768 dimensions) encrypted under the
user's key. The phone sends a query embedding, the server computes one score per unit without decrypting, and the
phone decrypts the scores and picks the top units. Scores are dot products of unit-normalized vectors (cosine).
Three server layouts:
  per-unit   one ciphertext per unit; plaintext query; dot product needs rotations.
  columns    one ciphertext per dimension holding that coordinate of every unit (slots = units); plaintext query:
             768 ciphertext-by-scalar products, no rotations.
  columns-eq the same layout with an encrypted query (one ciphertext per dimension), so the server also does not see
             the question: 768 ciphertext-by-ciphertext products.
Values are random unit vectors; timing does not depend on them, and the decrypted scores are checked against numpy.
Usage: OMP_NUM_THREADS=1 python3 he_search.py   (prints one RESULT line per layout and store size)
"""

import json
import time

import numpy as np
import tenseal as ts

DIM = 768
SIZES = [1164, 3907, 20000]  # the scripted day, the five ELITR meetings, about two weeks of conversation


def ctx():
    c = ts.context(ts.SCHEME_TYPE.CKKS, poly_modulus_degree=8192, coeff_mod_bit_sizes=[60, 40, 40, 60])
    c.global_scale = 2**40
    c.generate_galois_keys()
    return c


def unit(n, rng):
    x = rng.standard_normal((n, DIM))
    return x / np.linalg.norm(x, axis=1, keepdims=True)


def report(layout, n, secs, nbytes, err):
    print("RESULT " + json.dumps({"layout": layout, "units": n, "query_s": round(secs, 3),
                                  "store_mb": round(nbytes / 2**20, 1), "max_abs_err": float(f"{err:.2e}")}), flush=True)


def main():
    c, rng = ctx(), np.random.default_rng(0)
    slots = 8192 // 2
    for n in SIZES:
        v, q = unit(n, rng), unit(1, rng)[0]
        t = time.perf_counter()
        plain = v @ q
        report("plaintext", n, time.perf_counter() - t, v.astype(np.float32).nbytes, 0.0)

        if n <= 3907:  # per-unit layout grows slowly; the two smaller stores show its trend
            enc = [ts.ckks_vector(c, row.tolist()) for row in v]
            t = time.perf_counter()
            sc = [e.dot(q.tolist()) for e in enc]
            secs = time.perf_counter() - t
            got = np.array([s.decrypt()[0] for s in sc])
            report("per-unit", n, secs, sum(len(e.serialize()) for e in enc), np.abs(got - plain).max())

        blocks = [range(i, min(i + slots, n)) for i in range(0, n, slots)]
        cols = [[ts.ckks_vector(c, v[list(b), j].tolist()) for j in range(DIM)] for b in blocks]
        size = sum(len(x.serialize()) for blk in cols for x in blk)
        t = time.perf_counter()
        out = []
        for blk in cols:
            acc = blk[0] * float(q[0])
            for j in range(1, DIM):
                acc += blk[j] * float(q[j])
            out.append(acc)
        secs = time.perf_counter() - t
        got = np.concatenate([np.array(o.decrypt()) for o in out])
        report("columns", n, secs, size, np.abs(got - plain).max())

        if n <= 3907:  # 768 ciphertext products per block; the larger store follows linearly in blocks
            eq = [ts.ckks_vector(c, [float(q[j])] * len(blocks[0])) for j in range(DIM)]
            t = time.perf_counter()
            out = []
            for bi, blk in enumerate(cols):
                m = len(blocks[bi])
                qe = eq if m == len(blocks[0]) else [ts.ckks_vector(c, [float(q[j])] * m) for j in range(DIM)]
                acc = blk[0] * qe[0]
                for j in range(1, DIM):
                    acc += blk[j] * qe[j]
                out.append(acc)
            secs = time.perf_counter() - t
            got = np.concatenate([np.array(o.decrypt()) for o in out])
            report("columns-eq", n, secs, size, np.abs(got - plain).max())


if __name__ == "__main__":
    main()
