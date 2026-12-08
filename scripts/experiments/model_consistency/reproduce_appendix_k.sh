#!/usr/bin/env bash
# Recompute every number in paper appendix K from the stored runs and judgments (no model calls).
# Question set: 20 of the 22 questions where all six runs proposed events, fixed-seed draw
# (common.restrict, MC_CLEAN=1); the list is written to questions_20.json.
set -euo pipefail
cd "$(dirname "$0")/../../.."
export MC_CLEAN=1 PYTHONPATH=.
PYTHONPATH=. uv run python - <<'PY'
import json
from scripts.experiments.model_consistency.common import EXPERIMENT_DIR, restrict
qs = sorted(p.stem for p in (EXPERIMENT_DIR / "runs" / "gemini").glob("*.json"))
sel = restrict(qs)
assert len(sel) == 20, len(sel)
(EXPERIMENT_DIR / "questions_20.json").write_text(json.dumps(sel, indent=1), encoding="utf-8")
PY
for m in paired_report three_way judge_report containment key_overlap confusion; do
  uv run python -m scripts.experiments.model_consistency.$m > "experiments/model_consistency/log_$m.txt" 2>&1
done
PYTHONPATH=. uv run python - <<'PY'
import json
from math import comb
from scripts.experiments.model_consistency.common import EXPERIMENT_DIR, load_json
out = []
for q in json.load(open(EXPERIMENT_DIR / "questions_20.json")):
    n = len(load_json(EXPERIMENT_DIR / "runs" / "gemini" / f"{q}.json")["l2_reference"]["impacts"])
    k = min(5, n)
    out.append(sum(comb(k, i) * comb(n - k, k - i) / comb(n, k) * (i / (2 * k - i)) for i in range(k + 1)))
(EXPERIMENT_DIR / "chance_baseline.json").write_text(json.dumps({"mean_random_top5_jaccard": sum(out) / len(out)}))
PY
echo done
