"""LLM-judge whether two proposed events are the same real-world occurrence.

Builds every candidate event pair across the six runs that the rule matcher could
plausibly link (day within tolerance or unknown, and a shared article or some
text overlap), plus a random sample of pairs outside that prefilter to measure
what the prefilter misses. Each judge sees only the question and the two events'
title, claim and date -- not the quotes the rule matcher relies on, and not which
run an event came from. Verdicts are appended to judgments_<judge>.jsonl, so
reruns resume.
"""

import argparse
import asyncio
import itertools
import json
import random
from typing import Dict, List, Literal

from pydantic import BaseModel

from src.config import get_config
from src.core.database import GenericDatabase
from src.core.llm import LiteLLMClient
from src.services.evidence_quality.llm_client import LiteLLMStructuredClient
from scripts.experiments.model_consistency.analyze import (
    days_apart, event_sets, match, match_score,
)
from scripts.experiments.model_consistency.common import (
    EXPERIMENT_DIR, FREEZE_DIR, load_json, load_question,
)

LABELS = ["gemini", "gemini_r2", "gpt54", "gpt54_r2", "dsflash", "dsflash_r2"]
DAY_TOLERANCE = 3
OUTSIDE_SAMPLE = 200
JUDGES = {"gpt54": "openai/gpt-5.4-2026-03-05",
          "gemini": "gemini/gemini-3.1-pro-preview"}

PROMPT = """You are checking whether two event descriptions, written independently
from news articles for the same forecasting question, refer to the same real-world
occurrence. Judge only from the text given.

same: both describe the same specific occurrence (same actors, action and time),
  even if worded differently or one is more detailed.
related: different occurrences that belong to the same story, or one is a
  consequence, part or follow-up of the other.
different: unrelated occurrences.
Dates may differ by a few days because of reporting lag; that alone does not make
them different. Output JSON."""


class Verdict(BaseModel):
    label: Literal["same", "related", "different"]
    reason: str


def build_pairs() -> List[dict]:
    data = {l: {p.stem: load_json(p) for p in (EXPERIMENT_DIR / "runs" / l).glob("*.json")}
            for l in LABELS}
    questions = sorted(set.intersection(*(set(d) for d in data.values())))
    rng = random.Random(0)
    pairs: List[dict] = []
    outside: List[dict] = []
    for a, b in itertools.combinations(LABELS, 2):
        for q in questions:
            sa = event_sets(data[a][q])["proposed"]
            sb = event_sets(data[b][q])["proposed"]
            matched = set(match(sa, sb, DAY_TOLERANCE))
            for i, x in enumerate(sa):
                for j, y in enumerate(sb):
                    gap = days_apart(x["day"], y["day"])
                    shared = bool(x["quotes"].keys() & y["quotes"].keys())
                    overlap = len(x["text"] & y["text"]) / max(1, len(x["text"] | y["text"]))
                    row = {
                        "id": f"{a}|{b}|{q}|{i}|{j}", "question_id": q,
                        "a": {k: x[k] for k in ("title", "claim", "day")},
                        "b": {k: y[k] for k in ("title", "claim", "day")},
                        "rule_score": match_score(x, y, DAY_TOLERANCE),
                        "rule_matched": (i, j) in matched,
                    }
                    if (gap is None or gap <= DAY_TOLERANCE) and (shared or overlap >= 0.15):
                        pairs.append({**row, "stratum": "prefiltered"})
                    else:
                        outside.append({**row, "stratum": "outside", "pool_size": 0})
    sample = rng.sample(outside, min(OUTSIDE_SAMPLE, len(outside)))
    for row in sample:
        row["pool_size"] = len(outside)
    return pairs + sample


async def judge(model: str, pairs: List[dict], concurrency: int) -> None:
    db = GenericDatabase(FREEZE_DIR / "worldreasoner.db")
    questions = {q: load_question(db, q).question_text
                 for q in {p["question_id"] for p in pairs}}
    out_path = EXPERIMENT_DIR / f"judgments_{model.split('/')[0]}.jsonl"
    done = set()
    if out_path.is_file():
        done = {json.loads(l)["id"] for l in out_path.read_text(encoding="utf-8").splitlines()}
    base = get_config().llm
    client = LiteLLMClient({"model": model, "temperature": base.temperature, "timeout": 600})
    llm = LiteLLMStructuredClient(client)
    semaphore = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()

    async def one(pair: dict) -> None:
        payload = {"question": questions[pair["question_id"]],
                   "event_1": pair["a"], "event_2": pair["b"]}
        async with semaphore:
            try:
                verdict = Verdict.model_validate(
                    await llm.complete_json(PROMPT, json.dumps(payload), Verdict))
            except Exception as exc:  # one pair must not stop the batch
                print("failed", pair["id"], exc, flush=True)
                return
        async with lock:
            with out_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"id": pair["id"], "label": verdict.label,
                                         "reason": verdict.reason}, ensure_ascii=False) + "\n")

    todo = [p for p in pairs if p["id"] not in done]
    print(json.dumps({"judge": model, "todo": len(todo), "done": len(done)}), flush=True)
    await asyncio.gather(*(one(p) for p in todo))
    summary = client.usage_tracker.get_summary()
    print(json.dumps({"judge": model, "cost_usd": summary.estimated_cost_usd}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judge", action="append", choices=sorted(JUDGES), default=[])
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    path = EXPERIMENT_DIR / "judge_pairs.json"
    if path.is_file():
        pairs = load_json(path)
    else:
        pairs = build_pairs()
        path.write_text(json.dumps(pairs, indent=1, ensure_ascii=False), encoding="utf-8")
    kinds = {k: sum(p["stratum"] == k for p in pairs) for k in ("prefiltered", "outside")}
    print(json.dumps({"pairs": kinds, "execute": args.execute}))
    if args.execute:
        for name in args.judge:
            asyncio.run(judge(JUDGES[name], pairs, args.concurrency))


if __name__ == "__main__":
    main()
