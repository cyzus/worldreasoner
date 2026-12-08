"""Hindsight vs foresight key events (Sec. 5, App. G) -> outputs/knowable_events.json.

Every key event and forecast event is placed in one of three bins by its own
date, using the same split for every condition:
  * background - on or before the model's training cutoff;
  * recent     - after the cutoff but before the forecast's simulated date
                 (already happened, not in the weights, reachable only by
                 retrieval);
  * future     - on or after the simulated date (must be foreseen).
Hindsight = background + recent (before the simulated date); foresight = future.

Outputs, 7-day-gate run, 152-question subset, pinned forecasts:
  * recall   - share of a forecast's top-5 frozen key events recovered, per bin
               (Sec. 5 tab:hindsight pooled, App. G tab:horizon_recall per model);
  * delta    - SE Graph minus Causal hindsight/foresight recall, paired by
               question, 2,000-draw question bootstrap (seed 0);
  * events   - share of dated forecast events per bin (App. G tab:horizon_events);
  * accuracy - accuracy of forecasts that recover at least one key event of a
               side vs none, and the correct-minus-incorrect recall gap per side,
               pooled permutation over the five models as in conditional_tests.py
               (100,000 permutations, seed 0, two-sided), plus the within-question
               permutation of conditional_tests.within_question_test.
"""

import json
import random
import sys

import numpy as np
import pandas as pd

from common import COND_NAME, CUTOFF, PINNED, ROOT, common_ids, load_rows, save, snapshot_db

sys.path.insert(0, str(ROOT))
from keyset_robustness import frozen_keys  # noqa: E402
from conditional_tests import within_question_test  # noqa: E402

CONDS = ["structured_scenario", "worldreasoner", "oracle"]
BINS = ["background", "recent", "future"]
BOOT, N_PERM, SEED = 2000, 100000, 0


def dates(conn, fids):
    sim, fevents = {}, []
    for i in range(0, len(fids), 500):
        ch = fids[i:i + 500]
        ph = ",".join("?" * len(ch))
        for a, b in conn.execute(f"select id, simulated_date from forecasts where id in ({ph})", ch):
            sim[a] = (b or "")[:10]
        for a, f, b in conn.execute(
                f"select id, forecast_id, occurred_date from forecast_events where forecast_id in ({ph}) order by id", ch):
            fevents.append((a, f, (b or "")[:10]))
    return sim, fevents


def event_dates(conn, ids):
    out = {}
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        for a, b in conn.execute(f"select id, occurred_date from events where id in ({','.join('?' * len(ch))})", ch):
            out[a] = (b or "")[:10]
    return out


def bin_of(d, model, sim_date):
    if not d:
        return None
    if d <= CUTOFF[model]:
        return "background"
    return "recent" if d < sim_date else "future"


def gap(vals, labels):
    c = [v for v, l in zip(vals, labels) if l]
    i = [v for v, l in zip(vals, labels) if not l]
    return sum(c) / len(c) - sum(i) / len(i)


def perm_test(vals, labels):
    rng = random.Random(SEED)
    obs = gap(vals, labels)
    hits = sum(abs(gap(vals, rng.sample(labels, len(labels)))) >= abs(obs) - 1e-12 for _ in range(N_PERM))
    c = [v for v, l in zip(vals, labels) if l]
    i = [v for v, l in zip(vals, labels) if not l]
    return {"n": len(vals), "a": 100 * sum(c) / len(c), "b": 100 * sum(i) / len(i),
            "n_a": len(c), "n_b": len(i), "diff": 100 * obs, "p": hits / N_PERM}


def boot_delta(per_q, rng):
    """per_q: question -> list of per-model SE Graph minus Causal differences."""
    qs = sorted(per_q)
    obs = 100 * np.mean([v for q in qs for v in per_q[q]])
    bs = [100 * np.mean([v for q in rng.choice(qs, len(qs)) for v in per_q[q]]) for _ in range(BOOT)]
    return {"diff": obs, "ci": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))], "n_q": len(qs)}


def main():
    pinned = set(open(PINNED).read().split())
    rows = load_rows("gate7")
    common = common_ids(rows)
    rows = sorted((r for r in rows if r["question_id"] in common and r["condition"] in CONDS and r["forecast_id"] in pinned),
                  key=lambda r: r["forecast_id"])
    conn = snapshot_db()
    sim, fevents = dates(conn, [r["forecast_id"] for r in rows])
    by_fid = {r["forecast_id"]: r for r in rows}
    keys = frozen_keys(conn, {r["question_id"] for r in rows})
    kdate = event_dates(conn, sorted({k for v in keys.values() for k in v}))

    # Per forecast: recall per bin and side, and whether any key of a side was hit.
    slots, fc = [], []
    for r in rows:
        K = keys[r["question_id"]]
        if r["key_event_recall"] is None or not K:
            continue
        got = {p["hindsight_event_id"] for p in r["matched_pairs"] or []}
        s = sim[r["forecast_id"]]
        b = {k: bin_of(kdate.get(k, ""), r["m"], s) for k in K}
        for k in K:
            slots.append(dict(c=COND_NAME[r["condition"]], m=r["m"], q=r["question_id"], b=b[k] or "undated", hit=k in got))
        side = {"hind": [k for k in K if b[k] in ("background", "recent")], "fore": [k for k in K if b[k] == "future"]}
        fc.append(dict(c=COND_NAME[r["condition"]], m=r["m"], q=r["question_id"], ok=bool(r["is_correct"]),
                       **{f"{sd}_rec": (sum(k in got for k in ks) / len(ks) if ks else None) for sd, ks in side.items()},
                       **{f"{sd}_any": any(k in got for k in ks) for sd, ks in side.items()}))
    s = pd.DataFrame(slots)
    f = pd.DataFrame(fc)

    def rec(x):
        return {b: {"recall": 100 * x[x.b == b].hit.mean(), "n": int((x.b == b).sum())} for b in BINS} | {
            "undated": int((x.b == "undated").sum())}

    recall = {c: {"pooled": rec(x), **{m: rec(y) for m, y in x.groupby("m")}} for c, x in s.groupby("c")}

    # SE Graph minus Causal, paired by (question, model), bootstrapped over questions.
    rng = np.random.default_rng(SEED)
    delta = {}
    for sd in ("hind", "fore"):
        w = f.pivot_table(index=["q", "m"], columns="c", values=f"{sd}_rec").dropna(subset=["Causal", "SE Graph"])
        w["d"] = w["SE Graph"] - w["Causal"]
        delta[sd] = {"pooled": boot_delta({q: list(x.d) for q, x in w.groupby(level="q")}, rng)}
        for m, x in w.groupby(level="m"):
            delta[sd][m] = boot_delta({q: list(y.d) for q, y in x.groupby(level="q")}, rng)

    # Forecast events per bin.
    ev = []
    for _, fid, d in fevents:
        r = by_fid[fid]
        b = bin_of(d, r["m"], sim[fid])
        if b:
            ev.append(dict(c=COND_NAME[r["condition"]], m=r["m"], b=b))
    e = pd.DataFrame(ev)
    events = {c: {m: {"n": len(y), **{b: 100 * (y.b == b).mean() for b in BINS}} for m, y in x.groupby("m")}
              for c, x in e.groupby("c")}

    # Accuracy vs key-event recovery, per side.
    accuracy = {}
    for c, x in f.groupby("c"):
        for sd in ("hind", "fore"):
            y = x[x[f"{sd}_rec"].notna()]
            accuracy[f"{c}::{sd}::any"] = perm_test([float(v) for v in y.ok], list(y[f"{sd}_any"])) | within_question_test(
                [{"question_id": q, "is_correct": g, "v": float(v)} for q, g, v in zip(y.q, y[f"{sd}_any"], y.ok)], "v")
            accuracy[f"{c}::{sd}::gap"] = perm_test(list(y[f"{sd}_rec"]), list(y.ok)) | within_question_test(
                [{"question_id": q, "is_correct": g, "v": v} for q, g, v in zip(y.q, y.ok, y[f"{sd}_rec"])], "v")

    save("knowable_events.json", {"recall": recall, "delta": delta, "events": events, "accuracy": accuracy})
    for c in recall:
        p = recall[c]["pooled"]
        print(f"{c:9s} " + "  ".join(f"{b} {p[b]['recall']:5.1f} (n={p[b]['n']})" for b in BINS) + f"  undated {p['undated']}")
    for sd in delta:
        for m, v in delta[sd].items():
            print(f"delta {sd} {m:15s} {v['diff']:+5.1f} [{v['ci'][0]:.1f}, {v['ci'][1]:.1f}] nq={v['n_q']}")
    for k, v in accuracy.items():
        print(f"{k:28s} {v['a']:5.1f} (n={v['n_a']}) vs {v['b']:5.1f} (n={v['n_b']})  diff {v['diff']:+5.1f}  p={v['p']:.3f}  within {100 * v['within_diff']:+5.1f} p={v['p_within']:.3f} nq={v['mixed_questions']}")
    for c in events:
        for m, v in events[c].items():
            print(f"events {c:9s} {m:15s} n={v['n']:4d} " + " ".join(f"{b} {v[b]:4.1f}" for b in BINS))


if __name__ == "__main__":
    main()
