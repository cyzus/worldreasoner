"""Bounded collection feedback around the shared event stages."""

import json
from typing import Awaitable, Callable, List, Optional, Tuple, Type

from pydantic import BaseModel, Field

from src.services.evidence_quality.claim_repair import ClaimArticle, ClaimInput
from src.services.evidence_quality.event_stages import EventStages, ResearchContext, StageResult


class TargetedQueries(BaseModel):
    queries: List[str] = Field(min_length=2, max_length=2)


class CollectionBatch(BaseModel):
    articles: List[ClaimArticle] = Field(default_factory=list)
    diagnostics: dict = Field(default_factory=dict)


class CollectionRound(BaseModel):
    queries: List[str]
    new_article_ids: List[str]
    diagnostics: dict
    result: Optional[StageResult] = None
    error: Optional[str] = None


class CollectionLoopResult(BaseModel):
    rounds: List[CollectionRound] = Field(default_factory=list)
    stop_reason: str = "round_limit"


class CollectExtractVerify:
    def __init__(self, stages: EventStages, collect: Callable[[List[str]], Awaitable[CollectionBatch]],
                 max_rounds: int = 2,
                 stop_exceptions: Tuple[Type[Exception], ...] = ()) -> None:
        if not 1 <= max_rounds <= 3:
            raise ValueError("Use one to three collection rounds")
        self.stages = stages
        self.collect = collect
        self.max_rounds = max_rounds
        self.stop_exceptions = stop_exceptions

    async def run(self, context: ResearchContext, original: Optional[ClaimInput] = None,
                  initial_articles: Optional[List[ClaimArticle]] = None,
                  checkpoint: Optional[Callable[[CollectionLoopResult], None]] = None,
                  prior_result: Optional[CollectionLoopResult] = None) -> CollectionLoopResult:
        result = prior_result.model_copy(deep=True) if prior_result else CollectionLoopResult()
        articles = {a.article_id: a for a in initial_articles or []}
        previous = next((r.result for r in reversed(result.rounds) if r.result is not None), None)
        if previous and any(c.status == 'accepted' for c in previous.candidates):
            return result
        result.stop_reason = 'round_limit'
        for _ in range(len(result.rounds), self.max_rounds):
            try:
                plan = TargetedQueries.model_validate(await self.stages.llm.complete_json(
                "Plan exactly two concise web queries to obtain missing primary evidence. "
                "Use the question and original occurrence, not unrelated topic keywords. "
                "In repair mode target the original action or occurrence, not just the "
                "forecast question's eventual outcome. The original date is an unverified "
                "search hint, not an established fact. Use plain-text queries without "
                "quotation marks, Boolean operators, or date operators. "
                "Address the previous verification failures and date/identity uncertainties. "
                "Use collection diagnostics to change an unsuccessful query or source choice, "
                "especially when results fall outside the required reporting window. "
                'Do not reinterpret a different occurrence as a repair. Return a JSON instance '
                'with exactly this shape: {"queries": ["first actual search query", '
                '"second actual search query"]}. Replace the placeholders with real queries. '
                'Never return the schema, properties, or type declarations.',
                json.dumps({"context": context.model_dump(mode="json"),
                    "original": original.model_dump() if original else None,
                    "previous_round": previous.model_dump(mode="json") if previous else None,
                    "previous_collection": {
                        "queries": result.rounds[-1].queries,
                        "diagnostics": result.rounds[-1].diagnostics,
                        "error": result.rounds[-1].error,
                    } if result.rounds else None,
                    "existing_sources": [{"id": a.article_id, "title": a.title} for a in articles.values()]}),
                TargetedQueries,
                ))
            except Exception as exc:
                if isinstance(exc, self.stop_exceptions):
                    raise
                result.rounds.append(CollectionRound(queries=[], new_article_ids=[],
                    diagnostics={'stage': 'query_planning'}, error=str(exc)))
                result.stop_reason = 'query_planning_failed'
                if checkpoint:
                    checkpoint(result)
                break
            try:
                batch = await self.collect(plan.queries)
                new_ids = [a.article_id for a in batch.articles if a.article_id not in articles]
                articles.update({a.article_id: a for a in batch.articles})
                round_result = CollectionRound(queries=plan.queries, new_article_ids=new_ids,
                                               diagnostics=batch.diagnostics)
                if not new_ids and previous is not None:
                    round_result.result = previous
                    result.stop_reason = "no_new_evidence"
                elif articles:
                    previous = await self.stages.run(context, list(articles.values()), original)
                    round_result.result = previous
                else:
                    round_result.error = "No eligible cleaned articles collected"
                result.rounds.append(round_result)
            except Exception as exc:
                if isinstance(exc, self.stop_exceptions):
                    raise
                # Preserve completed rounds; collection or provider failure is not an event verdict.
                result.rounds.append(CollectionRound(queries=plan.queries, new_article_ids=[],
                    diagnostics={}, error=str(exc)))
            if previous and any(c.status == "accepted" for c in previous.candidates):
                result.stop_reason = "accepted_candidate"
            if checkpoint:
                checkpoint(result)
            if result.stop_reason in {"accepted_candidate", "no_new_evidence"}:
                break
        return result
