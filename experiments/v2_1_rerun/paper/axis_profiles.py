"""Per-axis model profiles (App. G, fig:axis_profiles) -> outputs/axis_profiles.json
and outputs/figures/axis_profiles.pdf.

Do the axes separate models, and do they separate them differently? For the two
conditions where all three axes are defined (SE Graph, Near-Res), on the
152-question subset of the 7-day-gate run:
  * per-axis model means and ranks (Acc, Brier, SrcP, KER);
  * per axis, which of the 10 model pairs differ: paired question bootstrap,
    two-sided p, Holm-corrected within each condition x axis family of 10;
  * Kendall tau between the axes' model rankings.
Each metric is averaged over the questions where it is defined for both models
of a pair (pairwise tests) or for the model (means).
"""

import itertools
import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy.stats import kendalltau  # noqa: E402

from common import COND_NAME, MODELS, OUT, common_ids, load_rows, paper_name, save  # noqa: E402

CONDS = ["worldreasoner", "oracle"]
AXES = ["Acc", "Brier", "SrcP", "KER"]
LOWER_BETTER = {"Brier"}
BOOT, SEED, ALPHA = 10000, 0, 0.05


def holm(p):
    order = np.argsort(p)
    adj = np.empty(len(p))
    run = 0.0
    for i, j in enumerate(order):
        run = max(run, min(1.0, (len(p) - i) * p[j]))
        adj[j] = run
    return adj


def pair_tests(x, axis, rng):
    piv = x.pivot_table(index="q", columns="m", values=axis)
    tests = []
    for m1, m2 in itertools.combinations(MODELS, 2):
        pair = piv[[m1, m2]].dropna()
        diff = (pair[m1] - pair[m2]).to_numpy()
        bs = diff[rng.integers(0, len(diff), (BOOT, len(diff)))].mean(axis=1)
        p = min(1.0, 2 * min((bs <= 0).mean(), (bs >= 0).mean()))
        tests.append({"a": m1, "b": m2, "n": len(diff), "diff": 100 * diff.mean(), "p": p})
    for t, a in zip(tests, holm(np.array([t["p"] for t in tests]))):
        t["p_holm"] = float(a)
        t["sig"] = bool(a < ALPHA)
    return tests


def figure(res, path):
    fig, axs = plt.subplots(1, 2, figsize=(6.4, 2.5), sharey=True)
    for ax, (cond, r) in zip(axs, res.items()):
        rank = np.array([[r["rank"][a][m] for a in AXES] for m in MODELS])
        ax.imshow(rank, cmap="Blues_r", vmin=0.2, vmax=6.5, aspect="auto")
        for i, m in enumerate(MODELS):
            for j, a in enumerate(AXES):
                v = r["mean"][a][m]
                txt = f"{v:.3f}" if a == "Brier" else f"{v:.1f}"
                ax.text(j, i, f"{txt}\n#{rank[i, j]}", ha="center", va="center", fontsize=7.5,
                        color="white" if rank[i, j] <= 2 else "black")
        ax.set_xticks(range(len(AXES)))
        ax.set_xticklabels([f"{a}\n{r['n_sig'][a]}/10" for a in AXES], fontsize=8)
        ax.set_yticks(range(len(MODELS)))
        ax.set_yticklabels(MODELS, fontsize=8)
        ax.set_title(paper_name(cond), fontsize=9)
        ax.tick_params(length=0)
        for s in ax.spines.values():
            s.set_visible(False)
    fig.tight_layout(w_pad=0.6)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def main():
    rows = load_rows("gate7")
    common = common_ids(rows)
    d = pd.DataFrame([
        dict(m=r["m"], cond=COND_NAME[r["condition"]], q=r["question_id"],
             Acc=float(r["is_correct"]) if r["is_correct"] is not None else np.nan,
             Brier=r["brier_score"], SrcP=r.get("exact_source_precision"), KER=r["key_event_recall"])
        for r in rows if r["question_id"] in common and r["condition"] in CONDS
    ]).astype({"Brier": float, "SrcP": float, "KER": float})
    rng = np.random.default_rng(SEED)
    res = {}
    for cond in [COND_NAME[c] for c in CONDS]:
        x = d[d.cond == cond]
        means = x.groupby("m")[AXES].mean().loc[MODELS]
        scale = {a: (1 if a == "Brier" else 100) for a in AXES}
        rank = {a: means[a].rank(ascending=a in LOWER_BETTER, method="min").astype(int) for a in AXES}
        tests = {a: pair_tests(x, a, rng) for a in AXES}
        signed = means.copy()
        for a in LOWER_BETTER:
            signed[a] = -signed[a]
        res[cond] = {
            "mean": {a: {m: float(scale[a] * means[a][m]) for m in MODELS} for a in AXES},
            "rank": {a: {m: int(rank[a][m]) for m in MODELS} for a in AXES},
            "top": {a: rank[a].idxmin() for a in AXES},
            "n_sig": {a: sum(t["sig"] for t in tests[a]) for a in AXES},
            "tests": tests,
            "tau": {f"{a1}-{a2}": float(kendalltau(signed[a1], signed[a2])[0])
                    for a1, a2 in itertools.combinations(AXES, 2)},
        }
    (OUT / "figures").mkdir(parents=True, exist_ok=True)
    figure(res, OUT / "figures/axis_profiles.pdf")
    save("axis_profiles.json", res)
    for cond, r in res.items():
        print(f"== {cond}  top: {r['top']}  separated: {r['n_sig']}")
        for a in AXES:
            for t in r["tests"][a]:
                if t["sig"]:
                    print(f"   {a}: {t['a']} vs {t['b']} {t['diff']:+.1f} (p_holm {t['p_holm']:.3f})")
        print("   tau:", {k: round(v, 2) for k, v in r["tau"].items()})


if __name__ == "__main__":
    main()
