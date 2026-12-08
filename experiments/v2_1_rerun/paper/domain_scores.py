"""SE Graph scores by paper domain -> outputs/domain_scores.json.

The 152-question evaluation subset, split into the seven merged paper
domains (domain_map.json, as in App. A). Per domain: Acc, Brier, SrcP and KER
for each model and averaged over models, with a 95% question-bootstrap CI on
the model-averaged values.
"""

import collections
import json

import numpy as np

from common import MODELS, SNAP, avg, common_ids, load_rows, save

COND = "worldreasoner"
KEYS = {"acc": "is_correct", "brier": "brier_score", "srcp": "exact_source_precision", "ker": "key_event_recall"}
BOOT, SEED = 1000, 0


def domains():
    dmap = json.loads((SNAP / "domain_map.json").read_text(encoding="utf-8"))
    qs = json.loads((SNAP / "questions.json").read_text(encoding="utf-8"))
    return {q["question_id"]: dmap["questions"].get(q["question_id"]) or dmap["labels"][q["domain"]] for q in qs}


def boot_ci(by_q, key, rng):
    """CI of the model-averaged mean, resampling questions."""
    qids = [q for q, rs in by_q.items() if any(r.get(key) is not None for r in rs)]
    if len(qids) < 2:
        return None
    stats = []
    for _ in range(BOOT):
        rs = [r for q in rng.choice(qids, len(qids)) for r in by_q[q]]
        stats.append(avg(rs, key))
    return [float(np.quantile(stats, 0.025)), float(np.quantile(stats, 0.975))]


def main():
    rows = load_rows("gate7")
    common = common_ids(rows)
    dom = domains()
    rows = [r for r in rows if r["question_id"] in common and r["condition"] == COND]
    by_dom = collections.defaultdict(list)
    for r in rows:
        by_dom[dom[r["question_id"]]].append(r)
    by_dom["All"] = rows
    rng = np.random.default_rng(SEED)
    out = {}
    for d, rs in sorted(by_dom.items(), key=lambda kv: -len(kv[1])):
        by_q = collections.defaultdict(list)
        for r in rs:
            by_q[r["question_id"]].append(r)
        entry = {"n_questions": len(by_q), "models": {}, "avg": {}}
        for m in MODELS:
            mr = [r for r in rs if r["m"] == m]
            entry["models"][m] = {k: avg(mr, f) for k, f in KEYS.items()}
        for k, f in KEYS.items():
            entry["avg"][k] = avg(rs, f)
            entry["avg"][f"{k}_ci"] = boot_ci(by_q, f, rng)
        out[d] = entry
    save("domain_scores.json", out)

    def pct(x, scale=100):
        return "  -  " if x is None else f"{scale * x:5.1f}"

    print(f"{'Domain':26s} {'n':>3s}  {'Acc':>5s} {'Brier':>6s} {'SrcP':>5s} {'KER':>5s}")
    for d, e in out.items():
        a = e["avg"]
        print(f"{d:26s} {e['n_questions']:3d}  {pct(a['acc'])} {a['brier']:6.3f} {pct(a['srcp'])} {pct(a['ker'])}")
    for k in ("acc", "ker"):
        print(f"\n{k.upper()} by model")
        print(f"{'Domain':26s} " + " ".join(f"{m[:12]:>12s}" for m in MODELS))
        for d, e in out.items():
            print(f"{d:26s} " + " ".join(f"{pct(e['models'][m][k]):>12s}" for m in MODELS))


if __name__ == "__main__":
    main()
