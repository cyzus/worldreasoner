"""Add one question's pairs to judge_pairs.json without disturbing existing ids.

Prefiltered pairs of the new question are appended (ids are deterministic). The
random outside sample is kept; its pool_size is raised to include the new question's
outside pairs, which assumes they leak at the same rate as the sampled ones.
"""

import json
import sys

from scripts.experiments.model_consistency.common import EXPERIMENT_DIR, load_json
from scripts.experiments.model_consistency.judge_pairs import build_pairs


def main(question_id: str) -> None:
    path = EXPERIMENT_DIR / "judge_pairs.json"
    pairs = load_json(path)
    if any(p["question_id"] == question_id for p in pairs):
        print("question already present")
        return
    fresh = build_pairs()
    new_pre = [p for p in fresh if p["question_id"] == question_id and p["stratum"] == "prefiltered"]
    new_pool = max(
        (p["pool_size"] for p in fresh if p["stratum"] == "outside"), default=0)
    for p in pairs:
        if p["stratum"] == "outside":
            p["pool_size"] = new_pool
    path.write_text(json.dumps(pairs + new_pre, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"added_prefiltered": len(new_pre), "pool_size": new_pool}))


if __name__ == "__main__":
    main(sys.argv[1])
