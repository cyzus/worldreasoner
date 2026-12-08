"""Compound-score check (App. G, tab:compound_score) -> outputs/compound_score.json.

The ten systems with all three axes (SE Graph, Near-Res): E = source
precision, R = key-event recall (missing graph -> 0), O = clip(1 - Brier/0.25).
Additive = mean of system-level z-scores; geometric = per-question mean of
cbrt(E * R * O). Binary questions with a Brier score and an SrcP value.
"""

import json

import numpy as np
import pandas as pd
from scipy.stats import kendalltau

from common import COND_NAME, common_ids, load_rows, save

CONDS = ["worldreasoner", "oracle"]
BOOT, SEED = 1000, 0


def z(s):
    return (s - s.mean()) / s.std()


def score(x):
    g = x.groupby("sys")[["E", "R", "O"]].mean()
    add = (z(g.E) + z(g.R) + z(g.O)) / 3
    geo = x.assign(G=np.cbrt(x.E * x.R * x.O)).groupby("sys").G.mean()
    return g, add, geo


def main():
    rows = load_rows("gate7")
    common = common_ids(rows)
    rows = [r for r in rows if r["question_id"] in common and r["condition"] in CONDS]
    d = pd.DataFrame([dict(sys=f"{r['m']} | {COND_NAME[r['condition']]}", q=r["question_id"],
                           E=r.get("exact_source_precision"), R=r["key_event_recall"], brier=r["brier_score"])
                      for r in rows])
    d = d[d.brier.notna() & d.E.notna()].copy()
    d["R"] = d.R.fillna(0)
    d["O"] = (1 - d.brier / 0.25).clip(0, 1)
    g, add, geo = score(d)

    rng = np.random.default_rng(SEED)
    qids = d.q.unique()
    by_q = {q: x for q, x in d.groupby("q")}
    boot = {"add": [], "geo": []}
    for _ in range(BOOT):
        x = pd.concat([by_q[q] for q in rng.choice(qids, len(qids))])
        _, a, gg = score(x)
        boot["add"].append(a.rank(ascending=False))
        boot["geo"].append(gg.rank(ascending=False))
    iv = {k: pd.concat(v, axis=1) for k, v in boot.items()}
    add_rank = add.rank(ascending=False, method="min")
    geo_rank = geo.round(3).rank(ascending=False, method="min")  # ties as printed share a rank
    n = d.groupby("sys").size()
    systems = []
    for s in add.sort_values(ascending=False).index:
        systems.append({
            "system": s, "E": 100 * g.E[s], "R": 100 * g.R[s], "O": 100 * g.O[s], "n": int(n[s]),
            "add": float(add[s]), "add_rank": int(add_rank[s]),
            "add_rank_ci": [int(iv["add"].loc[s].quantile(.025)), int(iv["add"].loc[s].quantile(.975))],
            "geo": float(geo[s]), "geo_rank": int(geo_rank[s]),
            "geo_rank_ci": [int(iv["geo"].loc[s].quantile(.025)), int(iv["geo"].loc[s].quantile(.975))],
        })
    out = {
        "n_range": [int(n.min()), int(n.max())],
        "tau_add_O": float(kendalltau(add, g.O)[0]),
        "tau_geo_O": float(kendalltau(geo, g.O)[0]),
        "tau_add_geo": float(kendalltau(add, geo)[0]),
        "systems": systems,
    }
    save("compound_score.json", out)
    print(json.dumps({k: v for k, v in out.items() if k != "systems"}))
    for s in systems:
        print(f"{s['system']:26s} E {s['E']:5.1f} R {s['R']:5.1f} O {s['O']:5.1f} n {s['n']} "
              f"add {s['add']:5.2f} #{s['add_rank']} {s['add_rank_ci']} geo {s['geo']:.3f} #{s['geo_rank']} {s['geo_rank_ci']}")


if __name__ == "__main__":
    main()
