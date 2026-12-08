"""Per-cell metrics for every eval run -> outputs/metrics_<run>.json.

Feeds the main results table (Sec. 5), the conditional-quality tables, the
Brier/log tables (App. F), the KER/SrcP, market-signal, semantic-matcher and
date-gate tables (App. G). A cell is (condition, model) over the 152
questions every model has.
"""

import collections

from common import CONDS, EVAL, MODELS, avg, common_ids, load_rows, save

KEYS = [
    "is_correct", "key_event_recall", "exact_source_precision", "brier_score", "log_score",
    "market_signal_recall", "market_signal_precision", "turning_point_signal_recall",
    "turning_point_signal_precision", "event_f1", "key_event_precision", "temporal_mae_days",
]


def split(rows):
    corr = [r for r in rows if r["is_correct"]]
    inc = [r for r in rows if not r["is_correct"]]
    return {
        k: {"n": len(rs), "ker": avg(rs, "key_event_recall"), "srcp": avg(rs, "exact_source_precision")}
        for k, rs in (("C", corr), ("I", inc))
    }


def run(name):
    rows = load_rows(name)
    common = common_ids(rows)
    cells = collections.defaultdict(list)
    for r in rows:
        if r["question_id"] in common:
            cells[(r["condition"], r["m"])].append(r)
    out = {"n_common": len(common), "cell": {}, "avg": {}, "cond": {}, "cond_model": {}}
    for c in CONDS:
        for m in MODELS:
            rs = cells[(c, m)]
            out["cell"][f"{c}::{m}"] = {"n": len(rs), **{k: avg(rs, k) for k in KEYS}}
            out["cond_model"][f"{c}::{m}"] = split(rs)
        allr = [r for m in MODELS for r in cells[(c, m)]]
        out["avg"][c] = {"n": len(allr), **{k: avg(allr, k) for k in KEYS}}
        out["cond"][c] = split(allr)
    save(f"metrics_{name}.json", out)
    print(name, "common questions", len(common))
    return common


if __name__ == "__main__":
    for name in EVAL:
        common = run(name)
    save("eval_subset_ids.json", sorted(common))
