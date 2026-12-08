"""Compare event sets and key-event rankings across the experiment's runs.

Event matching is deterministic: two events are the same occurrence when they
cite the same article with overlapping quote text and their days are within
--day-tolerance (a missing day on either side does not block a match). This is
a conservative proxy; unmatched pairs are listed in the JSON for LLM-judge or
manual review rather than being counted as agreement.
"""

import argparse
import itertools
import json
import random
import re
import sqlite3
from pathlib import Path
from statistics import mean
from typing import Dict, List, Optional, Sequence, Tuple

from scripts.experiments.model_consistency.common import (
    restrict,
    EXPERIMENT_DIR, FREEZE_DIR, USABLE_STATUSES, load_json,
)

TOKEN = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset("the a an of to in on and for by at is was were with as".split())

Event = Dict[str, object]
TEXT_FALLBACK = True


def tokens(text: str) -> set:
    return {t for t in TOKEN.findall(text.lower()) if t not in STOPWORDS}


def resolve_article_id(article_id: str, known: Sequence[str]) -> str:
    """Models sometimes drop the hash suffix of an id; accept a unique prefix."""
    if article_id in known:
        return article_id
    prefixed = [k for k in known if k.startswith(article_id)]
    return prefixed[0] if len(prefixed) == 1 else article_id


def event_view(event: dict, status: str, known_ids: Sequence[str]) -> Event:
    quotes: Dict[str, set] = {}
    for q in [*event.get("quotes", []), *event.get("date_quotes", [])]:
        key = resolve_article_id(q["article_id"], known_ids)
        quotes.setdefault(key, set()).update(tokens(q["text"]))
    day = event.get("occurrence_day")
    return {"title": event["title"], "claim": event["claim"], "day": day,
            "status": status, "quotes": quotes,
            "text": tokens(event["title"] + " " + event["claim"])}


def days_apart(a: Optional[str], b: Optional[str]) -> Optional[int]:
    if not a or not b:
        return None
    from datetime import date
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def match_score(a: Event, b: Event, tolerance: int) -> float:
    gap = days_apart(a["day"], b["day"])
    if gap is not None and gap > tolerance:
        return 0.0
    best = 0.0
    for article_id, ta in a["quotes"].items():
        tb = b["quotes"].get(article_id)
        if tb and ta and (small := min(len(ta), len(tb))):
            best = max(best, len(ta & tb) / small)
    if best >= 0.5:
        return best
    if TEXT_FALLBACK:
        # Events without usable quotes can only be matched by what they say.
        ta, tb = a["text"], b["text"]
        sim = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
        threshold = 0.5 if gap is not None else 0.6
        return sim if sim >= threshold else 0.0
    return 0.0


def match(a: Sequence[Event], b: Sequence[Event], tolerance: int) -> List[Tuple[int, int]]:
    """Greedy one-to-one matching, strongest pair first."""
    pairs = sorted(
        ((match_score(x, y, tolerance), i, j)
         for i, x in enumerate(a) for j, y in enumerate(b)),
        reverse=True,
    )
    used_a, used_b, out = set(), set(), []
    for score, i, j in pairs:
        if score > 0 and i not in used_a and j not in used_b:
            used_a.add(i)
            used_b.add(j)
            out.append((i, j))
    return out


def event_sets(run: dict) -> Dict[str, List[Event]]:
    cands = run["l1"]["candidates"]
    ids = run["article_ids"]
    return {
        "accepted": [event_view(c["event"], c["status"], ids) for c in cands
                     if c["status"] == "accepted"],
        # Everything the model proposed, whether or not verification passed;
        # separates "found different events" from "failed quote/date checks".
        "proposed": [event_view(c["event"], c["status"], ids) for c in cands],
    }


def pair_scores(n_a: int, n_b: int, m: int) -> Dict[str, float]:
    return {"jaccard": m / (n_a + n_b - m) if n_a + n_b - m else float("nan"),
            "f1": 2 * m / (n_a + n_b) if n_a + n_b else float("nan"),
            "n_a": n_a, "n_b": n_b, "matched": m}


def ranks(values: Sequence[float]) -> List[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(x: Sequence[float], y: Sequence[float]) -> float:
    if len(x) < 3:
        return float("nan")
    rx, ry = ranks(x), ranks(y)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else float("nan")


def top_k(impacts: List[dict], k: int) -> List[str]:
    """Top-k by magnitude * confidence; ties broken by event id for determinism."""
    ranked = sorted(impacts, key=lambda r: (-r["score"], r["event_id"]))
    return [r["event_id"] for r in ranked[:k]]


def finite(values: Sequence[float]) -> List[float]:
    return [v for v in values if v == v]


def boot_ci(values: Sequence[float], n: int = 2000, seed: int = 0) -> Tuple[float, float]:
    vals = finite(values)
    if len(vals) < 2:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(vals, k=len(vals))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


def summarize(values: Sequence[float]) -> Dict[str, object]:
    vals = finite(values)
    lo, hi = boot_ci(values)
    return {"mean": mean(vals) if vals else float("nan"), "ci95": [lo, hi], "n": len(vals)}


def reference_key_ids(question_ids: Sequence[str]) -> Dict[str, List[str]]:
    placeholders = ",".join("?" * len(question_ids))
    with sqlite3.connect(FREEZE_DIR / "worldreasoner.db") as conn:
        rows = conn.execute(
            f"select question_id, event_id from event_metric_eligibility "
            f"where is_key_event=1 and status in (?, ?) and question_id in ({placeholders})",
            (*USABLE_STATUSES, *question_ids)).fetchall()
    out: Dict[str, List[str]] = {}
    for qid, eid in rows:
        out.setdefault(qid, []).append(eid)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--day-tolerance", type=int, default=3)
    parser.add_argument("--strict-quotes-only", action="store_true",
                        help="Disable the text-similarity fallback (lower bound)")
    parser.add_argument("--out", default="report.json")
    args = parser.parse_args()
    global TEXT_FALLBACK
    TEXT_FALLBACK = not args.strict_quotes_only
    runs_dir = EXPERIMENT_DIR / "runs"
    labels = sorted(p.name for p in runs_dir.iterdir() if p.is_dir())
    data: Dict[str, Dict[str, dict]] = {
        label: {p.stem: load_json(p) for p in (runs_dir / label).glob("*.json")}
        for label in labels
    }
    question_ids = sorted(set.intersection(*(set(d) for d in data.values())))
    question_ids = restrict(question_ids)
    human_keys = reference_key_ids(question_ids)
    report: Dict[str, object] = {"k": args.k, "day_tolerance": args.day_tolerance,
                                 "questions": len(question_ids), "pairs": {}, "runs": {}}
    for label in labels:
        usage = [data[label][q]["usage"] for q in question_ids]
        sets = [event_sets(data[label][q]) for q in question_ids]
        cands = [c for q in question_ids for c in data[label][q]["l1"]["candidates"]]
        statuses: Dict[str, int] = {}
        for c in cands:
            statuses[c["status"]] = statuses.get(c["status"], 0) + 1
        report["runs"][label] = {
            "model": data[label][question_ids[0]]["model"],
            "cost_usd": sum(u["cost_usd"] for u in usage),
            "candidate_status": statuses,
            "mean_accepted": mean(len(s["accepted"]) for s in sets),
            "l2_reference_failed": sum(data[label][q]["l2_reference"]["status"] == "failed"
                                       for q in question_ids),
        }
    for a, b in itertools.combinations(labels, 2):
        per_q: Dict[str, List[float]] = {}
        detail = []
        for q in question_ids:
            ra, rb = data[a][q], data[b][q]
            sa, sb = event_sets(ra), event_sets(rb)
            for kind in ("accepted", "proposed"):
                m = match(sa[kind], sb[kind], args.day_tolerance)
                sc = pair_scores(len(sa[kind]), len(sb[kind]), len(m))
                per_q.setdefault(f"l1_{kind}_f1", []).append(sc["f1"])
                per_q.setdefault(f"l1_{kind}_jaccard", []).append(sc["jaccard"])
                if kind == "accepted":
                    detail.append({"question_id": q, **sc})
            # L2a: shared reference inventory, direct comparison of rankings.
            ia, ib = ra["l2_reference"]["impacts"], rb["l2_reference"]["impacts"]
            if ia and ib:
                ta, tb = top_k(ia, args.k), top_k(ib, args.k)
                shared = len(set(ta) & set(tb))
                per_q.setdefault("l2_ref_topk_jaccard", []).append(
                    shared / (len(ta) + len(tb) - shared))
                score_b = {r["event_id"]: r["score"] for r in ib}
                ids = [r["event_id"] for r in ia if r["event_id"] in score_b]
                per_q.setdefault("l2_ref_spearman", []).append(
                    spearman([r["score"] for r in ia if r["event_id"] in score_b],
                             [score_b[i] for i in ids]))
            # L2b: each model's own events; key events matched as occurrences.
            oa, ob = ra["l2_own"]["impacts"], rb["l2_own"]["impacts"]
            if oa and ob:
                own_a, own_b = sa["accepted"], sb["accepted"]
                key_a = [int(e[3:]) for e in top_k(oa, args.k)]
                key_b = [int(e[3:]) for e in top_k(ob, args.k)]
                ma = match([own_a[i] for i in key_a], [own_b[j] for j in key_b],
                           args.day_tolerance)
                per_q.setdefault("l2_own_topk_jaccard", []).append(
                    len(ma) / (len(key_a) + len(key_b) - len(ma)))
        report["pairs"][f"{a} vs {b}"] = {
            "metrics": {k: summarize(v) for k, v in per_q.items()},
            "per_question_accepted": detail}
    # Agreement of each run's reference-inventory top-k with the frozen human key events.
    for label in labels:
        overlaps = []
        for q in question_ids:
            impacts = data[label][q]["l2_reference"]["impacts"]
            keys = set(human_keys.get(q, []))
            if impacts and keys:
                top = set(top_k(impacts, args.k))
                overlaps.append(len(top & keys) / len(keys))
        report["runs"][label]["l2_ref_recall_of_frozen_key_events"] = summarize(overlaps)
    out = EXPERIMENT_DIR / args.out
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"runs": report["runs"],
                      "pairs": {k: v["metrics"] for k, v in report["pairs"].items()}},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
