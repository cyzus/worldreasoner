"""Share of key events chosen by Gemini but by neither other model, and vice versa.

Key events = top 5 of the shared frozen inventory (L2a). Replicate r in {1, 2}
compares gemini[_r2] with gpt54[_r2] and dsflash[_r2]. Baseline: Gemini vs its own
other run.
"""

import json
from statistics import mean
from typing import Dict, List, Set

from scripts.experiments.model_consistency.analyze import top_k
from scripts.experiments.model_consistency.common import EXPERIMENT_DIR, load_json, restrict


def keys(label: str, q: str) -> Set[str]:
    run = load_json(EXPERIMENT_DIR / "runs" / label / f"{q}.json")
    ref = run["l2_reference"]
    return set(top_k(ref["impacts"], 5)) if ref.get("status") == "ok" else set()


def main() -> None:
    qs = sorted(p.stem for p in (EXPERIMENT_DIR / "runs" / "gemini").glob("*.json"))
    qs = [q for q in qs if all((EXPERIMENT_DIR / "runs" / l / f"{q}.json").exists()
          for l in ("gemini", "gemini_r2", "gpt54", "gpt54_r2", "dsflash", "dsflash_r2"))]
    qs = restrict(qs)
    rows: List[Dict[str, float]] = []
    for q in qs:
        for suffix in ("", "_r2"):
            g = keys("gemini" + suffix, q)
            gpt, ds = keys("gpt54" + suffix, q), keys("dsflash" + suffix, q)
            g_other = keys("gemini_r2" if suffix == "" else "gemini", q)
            gpt_other = keys("gpt54_r2" if suffix == "" else "gpt54", q)
            ds_other = keys("dsflash_r2" if suffix == "" else "dsflash", q)
            if not (g and gpt and ds and g_other and gpt_other and ds_other):
                continue
            either, both = gpt | ds, gpt & ds
            rows.append({
                "n_gemini": len(g), "n_either": len(either),
                "g_not_either": len(g - either), "g_not_both": len(g - both),
                "either_not_g": len(either - g), "both_not_g": len(both - g),
                "n_both": len(both),
                "g_not_g2": len(g - g_other), "g2_not_g": len(g_other - g),
                "n_gpt": len(gpt), "gpt_not_g": len(gpt - g), "g_not_gpt": len(g - gpt),
                "gpt_not_gpt2": len(gpt - gpt_other),
                "n_ds": len(ds), "ds_not_g": len(ds - g), "g_not_ds": len(g - ds),
                "ds_not_ds2": len(ds - ds_other),
            })
    s = lambda k: sum(r[k] for r in rows)  # noqa: E731
    out = {
        "n_question_replicates": len(rows),
        "gemini_keys_in_neither_other": s("g_not_either") / s("n_gemini"),
        "gemini_keys_not_in_both_others": s("g_not_both") / s("n_gemini"),
        "other_keys_(either)_not_in_gemini": s("either_not_g") / s("n_either"),
        "other_keys_(both)_not_in_gemini": s("both_not_g") / s("n_both") if s("n_both") else None,
        "baseline_gemini_keys_not_in_own_rerun": s("g_not_g2") / s("n_gemini"),
        "gpt_keys_not_in_gemini": s("gpt_not_g") / s("n_gpt"),
        "gemini_keys_not_in_gpt": s("g_not_gpt") / s("n_gemini"),
        "baseline_gpt_keys_not_in_own_rerun": s("gpt_not_gpt2") / s("n_gpt"),
        "deepseek_keys_not_in_gemini": s("ds_not_g") / s("n_ds"),
        "gemini_keys_not_in_deepseek": s("g_not_ds") / s("n_gemini"),
        "baseline_deepseek_keys_not_in_own_rerun": s("ds_not_ds2") / s("n_ds"),
        "mean_n_either_per_question": mean(r["n_either"] for r in rows),
    }
    print(json.dumps(out, indent=1))
    (EXPERIMENT_DIR / "key_overlap.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
