"""Correct vs incorrect grounding gaps (Sec. 5 tab:conditional_quality) -> outputs/conditional_tests.json.

Permutation test on the correct-minus-incorrect mean difference: forecasts of
all five models are pooled and correctness labels are shuffled across them
(100,000 permutations, seed 0, two-sided).

The within-question test shuffles labels only among the forecasts for the same
question, so question difficulty cannot drive the gap (100,000 permutations,
seed 0, two-sided, Holm-corrected over the six tests). `within_diff` averages
the gap over questions that have both correct and incorrect forecasts.
"""

import random

import numpy as np

from common import avg, common_ids, load_rows, save

N_PERM = 100000
TESTS = [
    ("structured_scenario", "key_event_recall"),
    ("worldreasoner", "key_event_recall"),
    ("oracle", "key_event_recall"),
    ("search_enabled", "exact_source_precision"),
    ("worldreasoner", "exact_source_precision"),
    ("oracle", "exact_source_precision"),
]


def gap(vals, labels):
    c = [v for v, l in zip(vals, labels) if l]
    i = [v for v, l in zip(vals, labels) if not l]
    return sum(c) / len(c) - sum(i) / len(i)


def test(rows, key, rng):
    rows = [r for r in rows if r.get(key) is not None]
    vals = [r[key] for r in rows]
    labels = [bool(r["is_correct"]) for r in rows]
    obs = gap(vals, labels)
    hits = sum(abs(gap(vals, rng.sample(labels, len(labels)))) >= abs(obs) - 1e-12 for _ in range(N_PERM))
    return {
        "n": len(rows),
        "correct": avg([r for r in rows if r["is_correct"]], key),
        "incorrect": avg([r for r in rows if not r["is_correct"]], key),
        "diff": obs,
        "p": hits / N_PERM,
    }


def within_question_test(rows, key, seed=0):
    rows = [r for r in rows if r.get(key) is not None]
    qids = sorted({r["question_id"] for r in rows})
    group = np.array([qids.index(r["question_id"]) for r in rows])
    vals = np.array([r[key] for r in rows], dtype=float)
    labels = np.array([bool(r["is_correct"]) for r in rows])
    n_c = labels.sum()
    total = vals.sum()

    def gaps(lab):  # lab: (..., n) bool; the number of correct forecasts is fixed under the shuffle
        s = (lab * vals).sum(-1)
        return s / n_c - (total - s) / (len(vals) - n_c)

    obs = float(gaps(labels))
    base = np.argsort(group, kind="stable")
    rng = np.random.default_rng(seed)
    hits = 0
    for start in range(0, N_PERM, 5000):
        b = min(5000, N_PERM - start)
        keys = rng.random((b, len(vals)))
        perm = np.lexsort((keys, np.broadcast_to(group, keys.shape)), axis=-1)
        new = np.empty((b, len(vals)), dtype=bool)
        new[:, base] = labels[perm]
        hits += int((np.abs(gaps(new)) >= abs(obs) - 1e-12).sum())
    mixed = [g for g in range(len(qids)) if 0 < labels[group == g].sum() < (group == g).sum()]
    within = [vals[(group == g) & labels].mean() - vals[(group == g) & ~labels].mean() for g in mixed]
    return {"p_within": hits / N_PERM, "within_diff": float(np.mean(within)), "mixed_questions": len(mixed)}


def holm(ps):
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    out, running = [0.0] * len(ps), 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(ps) - rank) * ps[i]))
        out[i] = running
    return out


def main():
    rows = load_rows("gate7")
    common = common_ids(rows)
    out = {}
    for cond, key in TESTS:
        rs = [r for r in rows if r["question_id"] in common and r["condition"] == cond]
        res = test(rs, key, random.Random(0))
        res.update(within_question_test(rs, key))
        out[f"{cond}::{key}"] = res
    for k, ph in zip(out, holm([v["p_within"] for v in out.values()])):
        out[k]["p_within_holm"] = ph
    for k, res in out.items():
        print(f"{k:45s} diff={100 * res['diff']:+.2f} p={res['p']:.4f} "
              f"within={100 * res['within_diff']:+.2f} p_within={res['p_within']:.4f} holm={res['p_within_holm']:.4f}")
    save("conditional_tests.json", out)


if __name__ == "__main__":
    main()
