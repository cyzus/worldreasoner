"""Human validation aggregates (App. C, tab:annotation_t1/t2/t3) -> outputs/annotation.json.

The summaries are produced by three scripts that write into the freeze's
results folders, so run them on a scratch copy, never on the freeze itself:

    cp -r data/versions/v2_1_annotation_20260928 $COPY
    python scripts/analysis/summarize_validation_prolific.py --freeze $COPY --bootstrap 2000 --seed 20260928
    python scripts/analysis/summarize_binary_keyness_prolific.py --freeze $COPY --bootstrap 2000 --seed 20260928
    python scripts/analysis/summarize_binary_keyness_prolific.py --freeze $COPY --bootstrap 2000 --seed 20260928 --exclude-outcome No
    python scripts/analysis/keyness_rater_thresholds.py --freeze $COPY
    python annotation.py $COPY

Only aggregates are written; no rater or Prolific identifiers.
"""

import glob
import json
import sys
from pathlib import Path

from common import RERUN, save


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def t12(v):
    out = {"raters": v["raters"]}
    for name, c in v["cuts"].items():
        out[name] = {"items": c["items"], "ratings": c["ratings"], "rate": 100 * c["rate"],
                     "ci": [100 * x for x in c["ci"]], "ac1": c["gwet_ac1"], "po": 100 * c["po"], "kappa": c["fleiss_kappa"],
                     "tie_share": c["majority"]["tie"] / c["items"]}
    out["groups"] = {g: {"items": x["items"], "gate": 100 * x["gate"], "support_full": 100 * x["support_full"]}
                     for g, x in v["groups"].items()}
    return out


def t3(k, k_no, thr, benchmark):
    kn = k["keyness"]

    def pooled(stratum):
        cells = [kn[f"{stratum}/selected={s}"] for s in (False, True)]
        n = sum(c["items"] for c in cells)
        return {"items": n, "key_share": 100 * sum(c["items"] * c["mean_key_share"] for c in cells) / n}

    answers = load(RESULTS / "answers.json")
    qids = {a["item_id"].split("::")[0] for a in answers}
    u = k["unrelated_checks"]
    sel = k["selection"]
    return {
        "participants": k["participants"], "excluded": len(k["excluded"]),
        "raters": k["participants"] - len(k["excluded"]),
        "coverage": k["coverage"], "benchmark_questions": len(benchmark),
        "questions_in_benchmark": len(qids & benchmark),
        "polymarket_share": 100 * kn["source=polymarket"]["items"] / kn["all"]["items"],
        "key_share": {g: {"items": kn[g]["items"], "key_share": 100 * kn[g]["mean_key_share"]}
                      for g in ("all", "source=polymarket", "source=news", "selected=True", "selected=False")},
        "near": pooled("near"), "far": pooled("far"),
        "within_question": {"questions": sel["questions_with_both"], "diff": 100 * sel["within_question_diff"],
                            "ci": [100 * x for x in sel["within_question_diff_ci"]]},
        "by_rank": {r: {"items": x["items"], "key_share": 100 * x["mean_key_share"]}
                    for r, x in k["gradients"]["by_rank"].items()},
        "ac1_key_vs_none": k["agreement"]["key_vs_none"]["gwet_ac1"],
        "po_key_vs_none": 100 * k["agreement"]["key_vs_none"]["po"],
        "ac1_key_vs_none_selected": {s: k["agreement"]["key_vs_none_by_group"][f"selected={s}"]["gwet_ac1"]
                                     for s in (True, False)},
        "ac1_direction_by_outcome": {o: x["gwet_ac1"] for o, x in thr["direction_by_outcome"].items()},
        "score_auc": sel["score_auc_among_selected"], "auc_negatives": sel["auc_negatives"],
        "unanimous_none_pct": 100 * k["agreement"]["unanimity"]["all_none"],
        "unrelated_toward_pct": 100 * u["toward"] / sum(u.values()),
        "rasch": {"rater_bias_sd": thr["rasch"]["rater_bias_sd"], "item_ease_sd": thr["rasch"]["item_ease_sd"]},
        "without_No": {"questions": k_no["selection"]["questions_with_both"],
                       "diff": 100 * k_no["selection"]["within_question_diff"],
                       "ci": [100 * x for x in k_no["selection"]["within_question_diff_ci"]]},
    }


if __name__ == "__main__":
    copy = Path(sys.argv[1])
    v = load(copy / "validation/prolific/results/summary.json")
    RESULTS = copy / "binary_keyness/prolific/results"
    # The 274-question benchmark: every question in the unfiltered Vanilla run.
    benchmark = {r["question_id"] for r in load(Path(glob.glob(str(RERUN / "eval_vanilla_unfiltered_20261007/*latest.json"))[0]))["rows"]}
    out = {
        "pilot_raters_dropped": v["pilot_raters_dropped"],
        "t1": t12(v["t1"]), "t2": t12(v["t2"]),
        "t3": t3(load(RESULTS / "summary.json"), load(RESULTS / "summary_without_No.json"),
                 load(RESULTS / "rater_thresholds.json"), benchmark),
    }
    save("annotation.json", out)
    print(json.dumps(out["t3"], indent=1)[:3000])
