"""Validate the rule-based event matcher against LLM-judge verdicts, then redo the
cross-model vs same-model-rerun comparison with judge-based matching.

A pair counts as "same" for a judge variant when that judge says same; the
"consensus" variant requires both judges. Pairs outside the prefilter and outside
the random sample are treated as different, which understates judge matches by
the leakage estimated from the outside sample. Also writes a blind human-review
sheet (human_review.md) and its key (human_review_key.json).
"""

import argparse
import itertools
import json
import random
from collections import Counter
from statistics import mean
from typing import Callable, Dict, List, Sequence, Set, Tuple

from scripts.experiments.model_consistency.common import restrict, EXPERIMENT_DIR, load_json
from scripts.experiments.model_consistency.analyze import event_sets
from scripts.experiments.model_consistency.judge_pairs import LABELS

JUDGE_FILES = {"gpt54": "judgments_openai.jsonl", "gemini": "judgments_gemini.jsonl"}
MODELS = ["gemini", "gpt54", "dsflash"]


def load_verdicts(name: str) -> Dict[str, str]:
    path = EXPERIMENT_DIR / JUDGE_FILES[name]
    return {json.loads(l)["id"]: json.loads(l)["label"]
            for l in path.read_text(encoding="utf-8").splitlines()}


def kappa(a: Sequence[bool], b: Sequence[bool]) -> float:
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


def bootstrap(values: Sequence[float], n: int = 5000) -> List[float]:
    rng = random.Random(0)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(n))
    return [means[int(0.025 * n)], means[int(0.975 * n)]]


def greedy(pairs: List[Tuple[float, int, int]]) -> int:
    used_a: Set[int] = set()
    used_b: Set[int] = set()
    count = 0
    for _, i, j in sorted(pairs, reverse=True):
        if i not in used_a and j not in used_b:
            used_a.add(i)
            used_b.add(j)
            count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-size", type=int, default=20)
    args = parser.parse_args()
    pairs = load_json(EXPERIMENT_DIR / "judge_pairs.json")
    verdicts = {name: load_verdicts(name) for name in JUDGE_FILES}
    complete = [p for p in pairs if all(p["id"] in v for v in verdicts.values())]
    print(f"pairs judged by both: {len(complete)} / {len(pairs)}")
    same = {name: {p["id"]: verdicts[name][p["id"]] == "same" for p in complete}
            for name in JUDGE_FILES}
    same["consensus"] = {i: same["gpt54"][i] and same["gemini"][i] for i in same["gpt54"]}
    report: Dict[str, object] = {"n_pairs": len(complete)}

    ids = [p["id"] for p in complete]
    agree = {
        "label_agreement": mean(verdicts["gpt54"][i] == verdicts["gemini"][i] for i in ids),
        "same_kappa": kappa([same["gpt54"][i] for i in ids], [same["gemini"][i] for i in ids]),
        "label_counts": {n: dict(Counter(verdicts[n][i] for i in ids)) for n in JUDGE_FILES},
    }
    report["judge_agreement"] = agree
    print("judge agreement", json.dumps(agree))

    pre = [p for p in complete if p["stratum"] == "prefiltered"]
    outside = [p for p in complete if p["stratum"] == "outside"]
    validity: Dict[str, dict] = {}
    for variant, flags in same.items():
        matched = [p for p in pre if p["rule_matched"]]
        precision = mean(flags[p["id"]] for p in matched)
        judged_same = [p for p in pre if flags[p["id"]]]
        recall_in = mean(p["rule_matched"] for p in judged_same) if judged_same else float("nan")
        leak_rate = mean(flags[p["id"]] for p in outside) if outside else 0.0
        pool = outside[0]["pool_size"] if outside else 0
        missed_outside = leak_rate * pool
        recall = (sum(p["rule_matched"] for p in judged_same)
                  / (len(judged_same) + missed_outside)) if judged_same else float("nan")
        validity[variant] = {
            "rule_matches": len(matched), "precision_of_rule": precision,
            "judge_same_in_prefilter": len(judged_same),
            "recall_within_prefilter": recall_in,
            "outside_same_rate": leak_rate, "outside_pool": pool,
            "est_judge_same_outside": missed_outside, "est_overall_recall": recall,
        }
        print(f"[{variant}] rule precision {precision:.3f} (n={len(matched)}), "
              f"recall in prefilter {recall_in:.3f} (n={len(judged_same)}), "
              f"outside same {sum(flags[p['id']] for p in outside)}/{len(outside)}, "
              f"est overall recall {recall:.3f}")
    report["rule_validity"] = validity

    data = {l: {p.stem: load_json(p) for p in (EXPERIMENT_DIR / "runs" / l).glob("*.json")}
            for l in LABELS}
    questions = sorted(set.intersection(*(set(d) for d in data.values())))
    questions = restrict(questions)
    size = {(l, q): len(event_sets(data[l][q])["proposed"]) for l in LABELS for q in questions}
    by_group: Dict[Tuple[str, str, str], List[dict]] = {}
    for p in pre:
        a, b, q, _, _ = p["id"].split("|")
        by_group.setdefault((a, b, q), []).append(p)

    def f1_factory(flag: Callable[[dict], bool]) -> Callable[[str, str, str], float]:
        def f1(a: str, b: str, q: str) -> float:
            if (a, b, q) not in by_group and (b, a, q) in by_group:
                a, b = b, a
            na, nb = size[(a, q)], size[(b, q)]
            if not na or not nb:
                return float("nan")
            cands = [(p["rule_score"], int(p["id"].split("|")[3]), int(p["id"].split("|")[4]))
                     for p in by_group.get((a, b, q), []) if flag(p)]
            return 2 * greedy(cands) / (na + nb)
        return f1

    variants: Dict[str, Callable[[dict], bool]] = {"rule": lambda p: p["rule_matched"]}
    for name in same:
        variants[f"judge:{name}"] = (lambda n: lambda p: same[n][p["id"]])(name)
    out: Dict[str, dict] = {}
    for name, flag in variants.items():
        f1 = f1_factory(flag)
        rows = []
        for q in questions:
            cross = mean(mean(f1(x, y, q) for x in (a, f"{a}_r2") for y in (b, f"{b}_r2"))
                         for a, b in itertools.combinations(MODELS, 2))
            noise = {m: f1(m, f"{m}_r2", q) for m in MODELS}
            rows.append((cross, noise))
        valid = [(c, n) for c, n in rows if c == c and all(v == v for v in n.values())]
        diff = [c - mean(n.values()) for c, n in valid]
        entry = {"n_questions": len(valid), "cross": mean(c for c, _ in valid),
                 "noise": mean(mean(n.values()) for _, n in valid),
                 "diff": mean(diff), "diff_ci95": bootstrap(diff)}
        for m in MODELS:
            d = [c - n[m] for c, n in valid]
            entry[f"diff_vs_{m}_noise"] = {"noise": mean(n[m] for _, n in valid),
                                           "diff": mean(d), "ci95": bootstrap(d)}
        out[name] = entry
        print(f"{name:16} n={entry['n_questions']} cross={entry['cross']:.3f} "
              f"noise={entry['noise']:.3f} diff={entry['diff']:+.3f} "
              f"CI[{entry['diff_ci95'][0]:+.3f},{entry['diff_ci95'][1]:+.3f}]")
        for m in MODELS:
            d = entry[f"diff_vs_{m}_noise"]
            print(f"    vs {m} noise={d['noise']:.3f} diff={d['diff']:+.3f} "
                  f"CI[{d['ci95'][0]:+.3f},{d['ci95'][1]:+.3f}]")
    report["l1_f1"] = out

    rng = random.Random(1)
    groups = {
        "judges_disagree": [p for p in complete if same["gpt54"][p["id"]] != same["gemini"][p["id"]]],
        "rule_match_consensus_not_same": [p for p in pre if p["rule_matched"] and not same["consensus"][p["id"]]],
        "consensus_same_rule_not_matched": [p for p in pre if same["consensus"][p["id"]] and not p["rule_matched"]],
        "rule_match_consensus_same": [p for p in pre if p["rule_matched"] and same["consensus"][p["id"]]],
    }
    chosen: List[Tuple[str, dict]] = []
    for kind, rows in groups.items():
        chosen += [(kind, p) for p in rng.sample(rows, min(args.review_size, len(rows)))]
    rng.shuffle(chosen)
    lines = ["# Blind review: do these two events describe the same real-world occurrence?",
             "", "Fill `same` / `related` / `different` in the Label column.", ""]
    for n, (_, p) in enumerate(chosen, 1):
        lines += [f"## {n}", f"- Event 1: **{p['a']['title']}** ({p['a']['day']}) {p['a']['claim']}",
                  f"- Event 2: **{p['b']['title']}** ({p['b']['day']}) {p['b']['claim']}",
                  "- Label: ", ""]
    (EXPERIMENT_DIR / "human_review.md").write_text("\n".join(lines), encoding="utf-8")
    key = [{"n": n, "id": p["id"], "group": kind, "rule_matched": p["rule_matched"],
            "gpt54": verdicts["gpt54"][p["id"]], "gemini": verdicts["gemini"][p["id"]]}
           for n, (kind, p) in enumerate(chosen, 1)]
    (EXPERIMENT_DIR / "human_review_key.json").write_text(
        json.dumps(key, indent=1), encoding="utf-8")
    report["review_groups"] = {k: len(v) for k, v in groups.items()}
    print("review groups (available):", report["review_groups"])
    (EXPERIMENT_DIR / "judge_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
