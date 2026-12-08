"""Containment of the smaller proposed-event list in the larger one (L1), cross-model
vs same-model rerun, using the same judge-based matching as judge_report.

Containment = matched events / size of the smaller list. Unlike F1 it does not
penalise a pair for differing list sizes (GPT-5.4 proposes many events, Gemini few).
Also reports the size-ratio-controlled subset (lists within 2x of each other).
"""

import itertools
import json
from statistics import mean
from typing import Callable, Dict, List

from scripts.experiments.model_consistency.analyze import event_sets
from scripts.experiments.model_consistency.common import restrict, EXPERIMENT_DIR, load_json
from scripts.experiments.model_consistency.judge_pairs import LABELS
from scripts.experiments.model_consistency.judge_report import (
    MODELS,
    bootstrap,
    greedy,
    load_verdicts,
)


def main() -> None:
    pairs = load_json(EXPERIMENT_DIR / "judge_pairs.json")
    verdicts = {n: load_verdicts(n) for n in ("gpt54", "gemini")}
    pre = [p for p in pairs
           if p["stratum"] == "prefiltered" and all(p["id"] in v for v in verdicts.values())]
    same = {p["id"]: verdicts["gpt54"][p["id"]] == "same" and verdicts["gemini"][p["id"]] == "same"
            for p in pre}
    data = {l: {p.stem: load_json(p) for p in (EXPERIMENT_DIR / "runs" / l).glob("*.json")}
            for l in LABELS}
    questions = sorted(set.intersection(*(set(d) for d in data.values())))
    questions = restrict(questions)
    size = {(l, q): len(event_sets(data[l][q])["proposed"]) for l in LABELS for q in questions}
    groups: Dict[tuple, List[dict]] = {}
    for p in pre:
        a, b, q, _, _ = p["id"].split("|")
        groups.setdefault((a, b, q), []).append(p)

    def stats(a: str, b: str, q: str) -> Dict[str, float]:
        if (a, b, q) not in groups and (b, a, q) in groups:
            a, b = b, a
        na, nb = size[(a, q)], size[(b, q)]
        if not na or not nb:
            return {}
        cands = [(p["rule_score"], int(p["id"].split("|")[3]), int(p["id"].split("|")[4]))
                 for p in groups.get((a, b, q), []) if same[p["id"]]]
        m = greedy(cands)
        return {"f1": 2 * m / (na + nb), "contain": m / min(na, nb),
                "ratio": max(na, nb) / min(na, nb)}

    def agg(metric: str, only_balanced: bool, min_size: int = 0) -> Dict[str, object]:
        rows = []
        for q in questions:
            cross_vals, per_pair = [], []
            for a, b in itertools.combinations(MODELS, 2):
                s = [stats(x, y, q) for x in (a, f"{a}_r2") for y in (b, f"{b}_r2")]
                per_pair.append(s)
            noise = {m: stats(m, f"{m}_r2", q) for m in MODELS}
            allstats = [s for ps in per_pair for s in ps] + list(noise.values())
            if any(not s for s in allstats):
                continue
            if only_balanced and any(s["ratio"] > 2 for s in allstats):
                continue
            if min_size and any(size[(l, q)] < min_size for l in LABELS):
                continue
            cross = mean(s[metric] for ps in per_pair for s in ps)
            rows.append((cross, {m: noise[m][metric] for m in MODELS}))
        diff = [c - mean(n.values()) for c, n in rows]
        out: Dict[str, object] = {
            "n": len(rows), "cross": mean(c for c, _ in rows),
            "noise": mean(mean(n.values()) for _, n in rows),
            "diff": mean(diff), "ci95": bootstrap(diff) if len(diff) > 1 else None}
        return out

    result = {}
    for metric in ("f1", "contain"):
        for balanced in (False, True):
            key = f"{metric}{'_within2x' if balanced else ''}"
            result[key] = agg(metric, balanced)
            r = result[key]
            ci = r["ci95"]
            print(f"{key:18} n={r['n']:2} cross={r['cross']:.3f} noise={r['noise']:.3f} "
                  f"diff={r['diff']:+.3f} CI={ci and [round(x, 3) for x in ci]}")

    for k in (3, 2):
        for metric in ("f1", "contain"):
            key = f"{metric}_min{k}"
            result[key] = agg(metric, False, k)
            r = result[key]
            ci = r["ci95"]
            print(f"{key:18} n={r['n']:2} cross={r['cross']:.3f} noise={r['noise']:.3f} "
                  f"diff={r['diff']:+.3f} CI={ci and [round(x, 3) for x in ci]}")

    # pairwise cross-model containment, all 29 questions with both lists nonempty
    pw = {}
    for a, b in itertools.combinations(MODELS, 2):
        vals = [s["contain"] for q in questions
                for x in (a, f"{a}_r2") for y in (b, f"{b}_r2")
                if (s := stats(x, y, q))]
        pw[f"{a}~{b}"] = mean(vals)
    result["pairwise_containment"] = pw
    print("pairwise containment", json.dumps(pw))
    (EXPERIMENT_DIR / "containment_report.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
