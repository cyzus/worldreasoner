"""Paired comparison: is cross-model similarity lower than same-model rerun similarity?

Runs are labelled <model> and <model>_r2. For every question the similarity of
each cross-model pair is averaged ("cross"), the similarity of each model with
its own rerun is averaged ("noise"), and the paired difference cross - noise is
bootstrapped over questions. A difference near zero means switching models
changes the result no more than rerunning the same model.
"""

import argparse
import itertools
import json
import random
from statistics import mean
from typing import Callable, Dict, List, Sequence

from scripts.experiments.model_consistency.analyze import (
    event_sets, match, pair_scores, spearman, top_k,
)
from scripts.experiments.model_consistency.common import restrict, EXPERIMENT_DIR, load_json

Run = Dict[str, dict]


def l2_topk_jaccard(a: dict, b: dict, k: int, tol: int) -> float:
    ia, ib = a["l2_reference"]["impacts"], b["l2_reference"]["impacts"]
    if not ia or not ib:
        return float("nan")
    ta, tb = top_k(ia, k), top_k(ib, k)
    shared = len(set(ta) & set(tb))
    return shared / (len(ta) + len(tb) - shared)


def l2_spearman(a: dict, b: dict, k: int, tol: int) -> float:
    ia, ib = a["l2_reference"]["impacts"], b["l2_reference"]["impacts"]
    if not ia or not ib:
        return float("nan")
    score_b = {r["event_id"]: r["score"] for r in ib}
    shared = [r for r in ia if r["event_id"] in score_b]
    return spearman([r["score"] for r in shared], [score_b[r["event_id"]] for r in shared])


def l1_f1(kind: str) -> Callable[[dict, dict, int, int], float]:
    def metric(a: dict, b: dict, k: int, tol: int) -> float:
        sa, sb = event_sets(a)[kind], event_sets(b)[kind]
        if not sa or not sb:
            return float("nan")
        return pair_scores(len(sa), len(sb), len(match(sa, sb, tol)))["f1"]
    return metric


METRICS: Dict[str, Callable[[dict, dict, int, int], float]] = {
    "L2a top-k Jaccard (shared events)": l2_topk_jaccard,
    "L2a Spearman (shared events)": l2_spearman,
    "L1 F1, proposed events": l1_f1("proposed"),
    "L1 F1, accepted events": l1_f1("accepted"),
}


def bootstrap(values: Sequence[float], n: int = 5000) -> List[float]:
    rng = random.Random(0)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(n))
    return [means[int(0.025 * n)], means[int(0.975 * n)]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--day-tolerance", type=int, default=3)
    parser.add_argument("--out", default="paired_report.json")
    args = parser.parse_args()
    runs_dir = EXPERIMENT_DIR / "runs"
    data: Dict[str, Run] = {
        p.name: {f.stem: load_json(f) for f in p.glob("*.json")}
        for p in runs_dir.iterdir() if p.is_dir()
    }
    models = sorted(label for label in data if not label.endswith("_r2"))
    missing = [m for m in models if f"{m}_r2" not in data]
    if missing:
        raise ValueError(f"Missing rerun for {missing}; noise baseline needs <model>_r2")
    questions = sorted(set.intersection(*(set(d) for d in data.values())))
    questions = restrict(questions)
    cross_pairs = [(a, b) for a, b in itertools.combinations(models, 2)]
    out: Dict[str, object] = {"questions": len(questions), "k": args.k, "metrics": {}}
    for name, metric in METRICS.items():
        rows = []
        for q in questions:
            cross = [mean(metric(data[x][q], data[y][q], args.k, args.day_tolerance)
                          for x, y in itertools.product((a, f"{a}_r2"), (b, f"{b}_r2")))
                     for a, b in cross_pairs]
            noise = {m: metric(data[m][q], data[f"{m}_r2"][q], args.k, args.day_tolerance)
                     for m in models}
            rows.append((mean(cross), noise))
        entry: Dict[str, object] = {}
        valid = [(c, n) for c, n in rows
                 if c == c and all(v == v for v in n.values())]
        entry["n_questions"] = len(valid)
        if valid:
            cross_vals = [c for c, _ in valid]
            noise_mean = [mean(n.values()) for _, n in valid]
            diff = [c - n for c, n in zip(cross_vals, noise_mean)]
            entry.update(cross=mean(cross_vals), noise=mean(noise_mean),
                         diff=mean(diff), diff_ci95=bootstrap(diff))
            for m in models:
                per_model = [c - n[m] for c, n in valid]
                entry[f"diff_vs_{m}_noise"] = {
                    "noise": mean(n[m] for _, n in valid), "diff": mean(per_model),
                    "ci95": bootstrap(per_model)}
        out["metrics"][name] = entry
    path = EXPERIMENT_DIR / args.out
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    for name, e in out["metrics"].items():
        if e["n_questions"]:
            print(f"{name:36} n={e['n_questions']:2} cross={e['cross']:.3f} "
                  f"noise={e['noise']:.3f} diff={e['diff']:+.3f} "
                  f"CI[{e['diff_ci95'][0]:+.3f},{e['diff_ci95'][1]:+.3f}]")
            for m in models:
                d = e[f"diff_vs_{m}_noise"]
                print(f"    vs {m} rerun: noise={d['noise']:.3f} diff={d['diff']:+.3f} "
                      f"CI[{d['ci95'][0]:+.3f},{d['ci95'][1]:+.3f}]")
        else:
            print(f"{name:36} no valid questions")


if __name__ == "__main__":
    main()
