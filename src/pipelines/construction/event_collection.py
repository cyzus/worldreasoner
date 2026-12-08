"""Reuse construction collection and cleansing for event-verification feedback."""

from typing import List

from src.domain.models import Article, QualityStatus, Question
from src.pipelines.construction.models import SearchPlanDraft, SearchQuery
from src.services.evidence_quality.publication_anchor import article_anchor_is_verified
from src.services.evidence_quality.claim_repair import ClaimArticle
from src.services.evidence_quality.collection_loop import CollectionBatch


class EventEvidenceCollector:
    def __init__(self, pipeline, question: Question) -> None:
        self.pipeline = pipeline
        self.question = question
        self.seen_urls = set()

    async def __call__(self, queries: List[str]) -> CollectionBatch:
        plan = SearchPlanDraft(queries=[SearchQuery(query=q, rationale="Resolve event verification evidence gap") for q in queries])
        articles, rejected = await self.pipeline._collect_search_results(
            self.question, plan, self.seen_urls, include_source_urls=False)
        return await self._prepare(articles, rejected)

    async def collect_sources(self) -> CollectionBatch:
        """Collect explicit URLs through the same provenance and quality gates."""
        articles, rejected = await self.pipeline._collect_search_results(
            self.question, None, self.seen_urls, include_source_urls=True)
        return await self._prepare(articles, rejected)

    async def _prepare(self, articles, rejected) -> CollectionBatch:
        records = await self.pipeline._clean_articles(articles)
        approved = []
        statuses = {}
        for record in records:
            statuses[record.article_id] = {"status": record.status.value,
                "flags": [f.value for f in record.flags]}
            if (record.status != QualityStatus.COMPLETE or not record.clean_markdown
                    or not self.pipeline.quality.article_is_eligible_for_llm(record)):
                continue
            article = self.pipeline.db.get(Article, record.article_id)
            approved.append(ClaimArticle(article_id=record.article_id, title=article.title,
                content=record.clean_markdown, published_date=article.published_date.isoformat()
                if article_anchor_is_verified(article) else None))
        return CollectionBatch(articles=approved, diagnostics={
            "collected": len(articles), "approved": len(approved),
            "rejected": rejected, "quality": statuses})
