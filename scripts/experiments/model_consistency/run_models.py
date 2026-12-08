"""Run the evidence pipeline for several LLMs on one fixed article corpus per question.

L1: question-aware extraction + verification (EventStages) over the frozen cleaned
    articles. The accepted events are each model's event set.
L2: impact scoring toward the actual outcome, over (a) the frozen reference
    inventory shared by all models and (b) the model's own accepted events.
    Key events are the top-k by magnitude * confidence, as in event_eligibility.

Results are one JSON file per (run label, question), so reruns resume.
"""

import argparse
import asyncio
import json
import sys
import traceback
from pathlib import Path
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from src.config import get_config
from src.core.database import GenericDatabase
from src.core.llm import LiteLLMClient
from src.services.evidence_quality.event_stages import (
    EventStages, ResearchContext, STAGES_VERSION,
)
from src.services.evidence_quality.llm_client import LiteLLMStructuredClient
from scripts.experiments.model_consistency.common import (
    EXPERIMENT_DIR, FREEZE_DIR, claim_articles, load_json, load_question,
    outcome_event, reference_events,
)

IMPACT_VERSION = "model-consistency-impact-v1"
EXPERIMENT_TIMEOUT_S = 600  # full-dossier prompts exceed the 60s default

IMPACT_PROMPT = """You are scoring hindsight hypotheses for a forecasting dataset.
Given a forecast question, its actual outcome, and a numbered list of events that
happened before resolution, estimate how strongly each event influenced the actual
outcome. Use only the supplied text; no outside knowledge. Every alias must get
exactly one assessment. direction is toward (raises the chance of the actual
outcome), away, or neutral. magnitude and confidence are each in [0, 1]; use low
values when an event is only background or its link is speculative. Output JSON."""


class EventImpact(BaseModel):
    alias: str
    direction: Literal["toward", "away", "neutral"]
    magnitude: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    reasoning: str


class ImpactAssessment(BaseModel):
    impacts: List[EventImpact]


async def score_impacts(
    llm: LiteLLMStructuredClient,
    question_text: str,
    resolution_criteria: str,
    outcome: str,
    events: List[Dict[str, Optional[str]]],
) -> Dict[str, object]:
    """Score events; `events` items need id, title, description, date."""
    aliases = {f"E{i:02d}": e for i, e in enumerate(events, 1)}
    payload = {
        "question": question_text,
        "resolution_criteria": resolution_criteria,
        "actual_outcome": outcome,
        "events": [
            {"alias": a, "title": e["title"], "description": e["description"],
             "date": e["date"]}
            for a, e in aliases.items()
        ],
    }
    last_error = ""
    for _ in range(2):
        try:
            parsed = ImpactAssessment.model_validate(await llm.complete_json(
                IMPACT_PROMPT, json.dumps({**payload, "validation_errors": last_error}),
                ImpactAssessment,
            ))
            seen = [i.alias for i in parsed.impacts]
            if sorted(seen) != sorted(aliases):
                raise ValueError(f"Aliases mismatch: got {seen}, expected {sorted(aliases)}")
            rows = []
            for item in parsed.impacts:
                rows.append({
                    "event_id": aliases[item.alias]["id"], "alias": item.alias,
                    "direction": item.direction, "magnitude": item.magnitude,
                    "confidence": item.confidence,
                    "score": item.magnitude * item.confidence,
                    "reasoning": item.reasoning,
                })
            return {"status": "ok", "impacts": rows}
        except ValueError as exc:
            last_error = str(exc)
    return {"status": "failed", "error": last_error, "impacts": []}


def _usage(client: LiteLLMClient) -> Dict[str, object]:
    summary = client.usage_tracker.get_summary()
    return {"calls": client.usage_tracker.total_calls,
            "prompt_tokens": summary.prompt_tokens,
            "completion_tokens": summary.completion_tokens,
            "cost_usd": summary.estimated_cost_usd}


async def run_question(
    db: GenericDatabase, label: str, model: str, question_id: str, out_dir: Path,
) -> Dict[str, object]:
    target = out_dir / f"{question_id}.json"
    if target.is_file():
        return {"question_id": question_id, "status": "cached"}
    base = get_config().llm
    # Only completion parameters: embedding/review model names are rejected by OpenAI.
    config = {"model": model, "temperature": base.temperature,
              "timeout": EXPERIMENT_TIMEOUT_S}
    client = LiteLLMClient(config)
    llm = LiteLLMStructuredClient(client)
    question = load_question(db, question_id)
    outcome = outcome_event(db, question_id)
    articles = claim_articles(db, question_id)
    context = ResearchContext(
        question_id=question.id, question=question.question_text,
        resolution_criteria=question.resolution_criteria or "",
        options=question.options or [],
        forecast_start=(question.estimated_start_time.date()
                        if question.estimated_start_time else None),
        resolution_date=question.resolution_date.date(),
    )
    record: Dict[str, object] = {
        "label": label, "model": model, "question_id": question_id,
        "stages_version": STAGES_VERSION, "impact_version": IMPACT_VERSION,
        "article_ids": [a.article_id for a in articles],
    }
    # Models mis-copy long article ids (dropping the hash suffix). Show short
    # aliases so the experiment measures extraction, not id copying, and map the
    # quotes back to real ids for storage. Production EventStages passes long ids.
    alias_of = {a.article_id: f"A{i:02d}" for i, a in enumerate(articles, 1)}
    real_of = {alias: aid for aid, alias in alias_of.items()}
    aliased = [a.model_copy(update={"article_id": alias_of[a.article_id]})
               for a in articles]
    stages = await EventStages(llm).run(context, aliased)
    record["article_id_mode"] = "alias"
    record["l1"] = stages.model_dump(mode="json")
    for cand in record["l1"]["candidates"]:
        for field in ("quotes", "date_quotes"):
            for quote in cand["event"][field]:
                quote["article_id"] = real_of.get(quote["article_id"],
                                                  quote["article_id"])
    outcome_text = (f"{outcome.title}: {outcome.description}" if outcome
                    else str(question.ground_truth))
    own = [c.event for c in stages.candidates if c.status == "accepted"]
    own_events = [{"id": f"own{i}", "title": e.title, "description": e.claim,
                   "date": e.occurrence_day.isoformat() if e.occurrence_day else None}
                  for i, e in enumerate(own)]
    ref = reference_events(db, question_id)
    ref_events = [{"id": e.id, "title": e.title, "description": e.description,
                   "date": e.occurred_date.date().isoformat() if e.occurred_date else None}
                  for e in ref]
    args = (llm, question.question_text, question.resolution_criteria or "", outcome_text)
    record["l2_reference"] = await score_impacts(*args, ref_events) if ref_events else {
        "status": "empty", "impacts": []}
    record["l2_own"] = await score_impacts(*args, own_events) if own_events else {
        "status": "empty", "impacts": []}
    record["usage"] = _usage(client)
    target.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"question_id": question_id, "status": "done",
            "accepted": len(own), "cost_usd": record["usage"]["cost_usd"]}


async def main_async(args: argparse.Namespace) -> None:
    db = GenericDatabase(FREEZE_DIR / "worldreasoner.db")
    questions = [q["question_id"] for q in
                 load_json(EXPERIMENT_DIR / "questions.json")["questions"]]
    if args.limit:
        questions = questions[: args.limit]
    runs = [r.split("=", 1) for r in args.run]
    print(json.dumps({"runs": runs, "questions": len(questions), "execute": args.execute}))
    if not args.execute:
        return
    semaphore = asyncio.Semaphore(args.concurrency)

    async def one(label: str, model: str, qid: str) -> Dict[str, object]:
        out_dir = EXPERIMENT_DIR / "runs" / label
        out_dir.mkdir(parents=True, exist_ok=True)
        async with semaphore:
            try:
                result = await run_question(db, label, model, qid, out_dir)
            except Exception as exc:  # one question must not stop the batch
                traceback.print_exc(file=sys.stderr)
                result = {"question_id": qid, "status": "failed", "error": str(exc)}
        print(json.dumps({"label": label, **result}), flush=True)
        return result

    results = await asyncio.gather(
        *(one(l, m, q) for l, m in runs for q in questions))
    failed = [r for r in results if r["status"] == "failed"]
    if failed:
        raise RuntimeError(f"{len(failed)} question runs failed; rerun resumes the rest")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", required=True,
                        help="label=litellm_model_id; repeat a model with another "
                             "label for a same-model noise baseline")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--execute", action="store_true")
    asyncio.run(main_async(parser.parse_args()))
