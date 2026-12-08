"""End-to-end persistence tests for the construction orchestrator."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Type

import pytest
from pydantic import BaseModel

from src.config.pipeline import EvidenceSatisfactionConfig
from src.domain.models import (
    Article,
    ArticleQualityRecord,
    ApprovedEvidenceDossier,
    CausalHypothesis,
    Domain,
    Event,
    EventOutcomeImpact,
    ExplanationArtifact,
    GraphRevision,
    ImpactDirection,
    PipelineRun,
    QualityStatus,
    Question,
    QuestionType,
    SearchDossier,
)
from src.pipelines.construction.models import (
    AgentUsage,
    ArticleRelevanceDraft,
    CoverageAssessmentDraft,
    ExplanationDraft,
    GeneratedQuestionDraft,
    GraphDraft,
    SearchQuery,
    SearchPlanDraft,
)
from src.pipelines.construction.orchestrator import (
    ARTICLE_RELEVANCE_VERSION,
    ConstructionPipeline,
    EvidenceAbstentionError,
    RetrievalOutageError,
)
from src.services.pipeline_artifact_service import ArtifactValidationError
from src.services.question_monitor_service import QuestionMonitorService


class FakeRuntime:
    """Return schema-valid outputs while deriving aliases from live artifacts."""

    model_id = "fake/structured"

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        payload = json.loads(user_input)
        if output_type is GeneratedQuestionDraft:
            output = GeneratedQuestionDraft(
                question_text="Did the test organization publish the resolved result?",
                question_type="binary",
                domain="general",
                difficulty=2,
                resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
                estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                resolution_criteria="The official publication reports the result.",
                ground_truth="yes",
                resolution_reasoning="The supplied reporting confirms publication.",
            )
        elif output_type is SearchPlanDraft:
            output = SearchPlanDraft(
                queries=[
                    {"query": "test result", "rationale": "resolution"},
                    {"query": "test timeline", "rationale": "timeline"},
                ],
                intended_coverage=["outcome", "timeline"],
            )
        elif output_type is CoverageAssessmentDraft:
            output = CoverageAssessmentDraft(
                ready=True,
                ledger={
                    "outcome_resolution_supported": True,
                    "timeline_covered": True,
                    "key_developments_supported": True,
                    "counterevidence_considered": True,
                    "citations_traceable": True,
                },
                covered_aspects=["outcome", "timeline"],
                rationale="Three independent snapshots cover both aspects.",
            )
        elif output_type is ArticleRelevanceDraft:
            output = ArticleRelevanceDraft(
                relevant=True,
                supports_evidence_need=True,
                evidence_role="antecedent",
                matched_entities=["test organization"],
                reason="The article directly supports the requested test evidence.",
            )
        elif output_type is ExplanationDraft:
            evidence = payload["evidence"]
            output = ExplanationDraft(
                sections=[
                    {
                        "id": "Resolution",
                        "text": "The result followed two dated developments.",
                        "citation_aliases": ["A01", "A02"],
                    }
                ],
                event_candidates=[
                    {
                        "alias": "E01",
                        "title": "Initial development",
                        "description": (
                            "The organization announced the initial development."
                        ),
                        "occurred_date": "2024-01-10T00:00:00Z",
                        "evidence_refs": [
                            {
                                "article_alias": "A01",
                                "article_version_id": evidence[0]["article_version_id"],
                                "support_type": "direct",
                            }
                        ],
                    },
                    {
                        "alias": "E02",
                        "title": "Final development",
                        "description": (
                            "The organization confirmed the final development."
                        ),
                        "occurred_date": "2024-01-20T00:00:00Z",
                        "evidence_refs": [
                            {
                                "article_alias": "A02",
                                "article_version_id": evidence[1]["article_version_id"],
                                "support_type": "direct",
                            }
                        ],
                    },
                ],
            )
        elif output_type is GraphDraft:
            actual_outcome_alias = next(
                item["alias"]
                for item in payload["outcomes"]
                if item["is_actual_outcome"]
            )
            output = GraphDraft(
                nodes=[
                    {
                        "alias": "E01",
                        "title": "Initial development",
                        "description": (
                            "The organization announced the initial development."
                        ),
                        "domain": "general",
                        "event_type": "milestone",
                        "occurred_date": "2024-01-10T00:00:00Z",
                        "evidence_aliases": ["A01"],
                    },
                    {
                        "alias": "E02",
                        "title": "Final development",
                        "description": (
                            "The organization confirmed the final development."
                        ),
                        "domain": "general",
                        "event_type": "milestone",
                        "occurred_date": "2024-01-20T00:00:00Z",
                        "evidence_aliases": ["A02"],
                    },
                ],
                edges=[
                    {
                        "source_alias": "E01",
                        "target_alias": "E02",
                        "relation": "enables",
                        "reasoning": "The initial step enabled confirmation.",
                        "strength": 0.7,
                        "confidence": 0.8,
                        "evidence_aliases": ["A01", "A02"],
                    },
                    {
                        "source_alias": "E02",
                        "target_alias": actual_outcome_alias,
                        "relation": "causes",
                        "reasoning": "Confirmation established the outcome.",
                        "strength": 0.9,
                        "confidence": 0.9,
                        "evidence_aliases": ["A02"],
                    },
                ],
                outcome_impacts=[
                    {
                        "event_alias": alias,
                        "outcome_alias": outcome["alias"],
                        "direction": (
                            "positive"
                            if outcome["is_actual_outcome"]
                            else "negative"
                        ),
                        "magnitude": 0.6,
                        "confidence": 0.8,
                        "reasoning": "This development supported the resolved outcome.",
                        "evidence_aliases": [article_alias],
                    }
                    for alias, article_alias in (("E01", "A01"), ("E02", "A02"))
                    for outcome in payload["outcomes"]
                ],
            )
        else:
            raise AssertionError(f"Unexpected output type: {output_type}")
        return output, AgentUsage(total_tokens=10, requests=1)


class RepairingFakeRuntime(FakeRuntime):
    """Return one undersized event inventory before repairing it."""

    def __init__(self) -> None:
        self.explanation_calls = 0

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        output, usage = await super().run_structured(
            name,
            instructions,
            user_input,
            output_type,
            max_turns,
        )
        if output_type is ExplanationDraft:
            self.explanation_calls += 1
            if self.explanation_calls == 1:
                assert isinstance(output, ExplanationDraft)
                output.event_candidates = output.event_candidates[:1]
        return output, usage


class CitationRepairingFakeRuntime(FakeRuntime):
    """Return a stale opaque version ID while retaining the correct alias."""

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        output, usage = await super().run_structured(
            name,
            instructions,
            user_input,
            output_type,
            max_turns,
        )
        if output_type is ExplanationDraft:
            assert isinstance(output, ExplanationDraft)
            output.event_candidates[0].evidence_refs[0].article_version_id = (
                "stale-version-id"
            )
        return output, usage


class GraphRepairingFakeRuntime(FakeRuntime):
    """Require the rejected graph to be supplied to the repair call."""

    def __init__(self) -> None:
        self.graph_calls = 0

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        output, usage = await super().run_structured(
            name,
            instructions,
            user_input,
            output_type,
            max_turns,
        )
        if output_type is GraphDraft:
            self.graph_calls += 1
            payload = json.loads(user_input)
            if self.graph_calls == 1:
                assert isinstance(output, GraphDraft)
                output.outcome_impacts = output.outcome_impacts[:1]
            else:
                assert payload["previous_graph"] is not None
                assert any(
                    error.startswith("missing_outcome_impact:E02:")
                    for error in payload["validation_errors"]
                )
                assert name == "GraphRepairer"
        return output, usage


class TemporalGraphRepairingFakeRuntime(FakeRuntime):
    """Return a temporally invalid graph before correcting it."""

    def __init__(self) -> None:
        self.graph_calls = 0

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        output, usage = await super().run_structured(
            name,
            instructions,
            user_input,
            output_type,
            max_turns,
        )
        if output_type is GraphDraft:
            self.graph_calls += 1
            payload = json.loads(user_input)
            if self.graph_calls == 1:
                assert isinstance(output, GraphDraft)
                output.nodes[0].occurred_date = datetime(
                    2024, 3, 1, tzinfo=timezone.utc
                )
            else:
                assert "event_after_resolution:E01" in payload[
                    "validation_errors"
                ]
                assert "non_chronological_edge:E01->E02" in payload[
                    "validation_errors"
                ]
        return output, usage


class ComplementRepairingFakeRuntime(FakeRuntime):
    """Return inconsistent binary impacts before correcting them."""

    def __init__(self) -> None:
        self.graph_calls = 0

    async def run_structured(
        self,
        name: str,
        instructions: str,
        user_input: str,
        output_type: Type[BaseModel],
        max_turns: int = 4,
    ) -> tuple[BaseModel, AgentUsage]:
        output, usage = await super().run_structured(
            name,
            instructions,
            user_input,
            output_type,
            max_turns,
        )
        if output_type is GraphDraft:
            self.graph_calls += 1
            payload = json.loads(user_input)
            if self.graph_calls == 1:
                assert isinstance(output, GraphDraft)
                output.outcome_impacts[1].direction = ImpactDirection.POSITIVE
            else:
                assert any(
                    error.startswith("non_complementary_binary_impacts:E01")
                    for error in payload["validation_errors"]
                )
        return output, usage


class StubConstructionPipeline(ConstructionPipeline):
    """Replace network collection while retaining real quality artifacts."""

    def _search(self, query: str) -> List[dict[str, object]]:
        return [{"title": "Seed", "url": "https://example.test", "content": query}]

    async def _collect_search_results(self, question, plan, **kwargs):
        round_number = getattr(self, "collection_rounds", 0) + 1
        self.collection_rounds = round_number
        start = (round_number - 1) * 3
        articles = []
        for index in range(start, start + 3):
            article = Article(
                id=f"article-{index}",
                title=f"Evidence article {index}",
                content=("Substantive evidence sentence. " * 20),
                url=f"https://source-{index % 3}.example.test/{index}",
                source=f"source-{index % 3}.example.test",
                published_date=datetime(2024, 1, 10 + index, tzinfo=timezone.utc),
                domain=Domain.GENERAL,
                collected_for_question_id=question.id,
            )
            self.db.save(Article, article)
            articles.append(article)
        return articles, {}

    async def _clean_articles(self, articles):
        records = []
        for article in articles:
            record = self.quality.process_article(article)
            record.clean_markdown = article.content
            record.status = QualityStatus.COMPLETE
            self.db.save(ArticleQualityRecord, record)
            records.append(record)
        return records


class StalledConstructionPipeline(StubConstructionPipeline):
    """Return the same article in every recovery round."""

    async def _collect_search_results(self, question, plan, **kwargs):
        self.collection_rounds = getattr(self, "collection_rounds", 0) + 1
        article = Article(
            id="stalled-article",
            title="Only available evidence article",
            content=("Substantive evidence sentence. " * 20),
            url="https://example.test/stalled",
            source="example.test",
            published_date=datetime(2024, 1, 10, tzinfo=timezone.utc),
            domain=Domain.GENERAL,
            collected_for_question_id=question.id,
        )
        self.db.save(Article, article)
        return [article], {}


class NoiseReturningPipeline(StubConstructionPipeline):
    """Fetch plenty every round while nothing survives relevance.

    This is the shape of a search backend answering every query with
    on-topic-looking noise, which is what the 2026-09-22 rebuild ran against.
    """

    async def _collect_search_results(self, question, plan, **kwargs):
        self.collection_rounds = getattr(self, "collection_rounds", 0) + 1
        articles = []
        for index in range(25):
            article = Article(
                id=f"noise-{self.collection_rounds}-{index}",
                title=f"Unrelated page {index}",
                content=("Unrelated boilerplate sentence. " * 20),
                url=f"https://example.test/noise/{self.collection_rounds}/{index}",
                source="example.test",
                published_date=datetime(2024, 1, 10, tzinfo=timezone.utc),
                domain=Domain.GENERAL,
                collected_for_question_id=question.id,
            )
            self.db.save(Article, article)
            articles.append(article)
        return articles, {}

    async def _filter_question_relevant_articles(self, *args, **kwargs):
        del args, kwargs
        return [], [], AgentUsage()


@pytest.mark.asyncio
async def test_reports_retrieval_outage_instead_of_abstaining(
    tmp_path: Path,
) -> None:
    """Volume in, nothing out, is a backend fault and must not read as thinness."""
    pipeline = NoiseReturningPipeline(
        db_path=tmp_path / "retrieval-outage.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
        max_evidence_rounds=2,
    )

    with pytest.raises(RetrievalOutageError, match="none passed relevance"):
        await pipeline.run("resolved test event")

    run = pipeline.db.get_many(PipelineRun)[0]
    assert run.status.value == "failed"


def test_search_simplifies_backend_incompatible_date_operators(
    monkeypatch,
) -> None:
    calls = []

    class FakeWebSearchTool:
        def _get_structured_results(self, query, **kwargs):
            del kwargs
            calls.append(query)
            if "after:" in query:
                return []
            return [{"url": "https://example.test/result", "title": "Result"}]

    monkeypatch.setattr(
        "src.pipelines.construction.orchestrator.WebSearchTool",
        FakeWebSearchTool,
    )
    pipeline = object.__new__(ConstructionPipeline)
    pipeline.max_search_results = 1

    results = pipeline._search(
        '"Donald Trump" AND "2024 election" '
        "after:2024-11-05 before:2024-11-08"
    )

    assert [item["url"] for item in results] == [
        "https://example.test/result"
    ]
    assert len(calls) == 2
    assert "after:" not in calls[1]


def test_targeted_search_query_clamps_dates_and_requires_entities(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "targeted-query.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=8,
            hindsight_reporting_delay_days=30,
        ),
    )
    question = Question(
        id="targeted-query-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    query = SearchQuery(
        query="official result",
        rationale="Fill the outcome-resolution gap.",
        evidence_need="outcome resolution support",
        required_entities=["Test Organization"],
        date_start="2023-01-01",
        date_end="2025-01-01",
        preferred_source_types=["official"],
    )

    rendered = pipeline._build_search_query(question, query)

    assert '"Test Organization"' in rendered
    assert "after:2024-01-01" in rendered
    assert "before:2024-03-02" in rendered


def test_url_normalization_collapses_tracking_variants() -> None:
    first = ConstructionPipeline._normalize_url(
        "HTTPS://WWW.Example.com/story/?utm_source=newsletter&b=2&a=1#section"
    )
    second = ConstructionPipeline._normalize_url(
        "https://www.example.com/story?a=1&b=2"
    )

    assert first == "https://www.example.com/story?a=1&b=2"
    assert first == second


def test_publication_date_provenance_is_persisted(tmp_path: Path) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "publication-provenance.db",
        runtime=FakeRuntime(),
    )
    article = Article(
        id="article-with-assumed-date",
        title="Article with unavailable publication metadata",
        content="Substantive article content. " * 10,
        url="https://example.test/article",
        source="example.test",
        published_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
    )
    pipeline.db.save(Article, article)

    pipeline._set_publication_date_provenance(
        article.id,
        "assumed_resolution_missing_date",
    )

    stored = pipeline.db.get(Article, article.id)
    assert stored is not None
    assert stored.metadata["publication_date_provenance"] == (
        "assumed_resolution_missing_date"
    )
    assert stored.metadata["publication_date_verified"] is False
    assert stored.metadata["publication_date_status"] == "unknown"


def test_labeled_publication_date_repairs_assumed_date(tmp_path: Path) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "labeled-publication-date.db",
        runtime=FakeRuntime(),
    )
    article = Article(
        id="article-with-labeled-date",
        title="Agency announces a newly approved treatment",
        content=(
            "For Immediate Release:\n:   January 12, 2026\n\n"
            + "The agency announced a newly approved treatment. " * 10
        ),
        url="https://example.test/press-release",
        source="example.test",
        published_date=datetime(2026, 2, 1, tzinfo=timezone.utc),
        domain=Domain.HEALTH,
    )
    pipeline.db.save(Article, article)

    pipeline._set_publication_date_provenance(
        article.id,
        "assumed_resolution_explicit_source",
    )

    stored = pipeline.db.get(Article, article.id)
    assert stored is not None
    assert stored.published_date == datetime(2026, 1, 12, tzinfo=timezone.utc)
    assert stored.metadata["publication_date_provenance"] == "content_labeled_date"
    assert stored.metadata["publication_date_verified"] is True


def test_event_or_approval_date_does_not_verify_article_date(tmp_path: Path) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "ambiguous-publication-date.db",
        runtime=FakeRuntime(),
    )
    article = Article(
        id="article-with-event-date-only",
        title="Treatment information without a publication timestamp",
        content=(
            "Approval date: January 12, 2026\n\n"
            + "The treatment was approved on January 12, 2026. " * 10
        ),
        url="https://example.test/treatment-summary",
        source="example.test",
        published_date=datetime(2026, 2, 1, tzinfo=timezone.utc),
        domain=Domain.HEALTH,
    )
    pipeline.db.save(Article, article)

    pipeline._set_publication_date_provenance(
        article.id,
        "assumed_resolution_explicit_source",
    )

    stored = pipeline.db.get(Article, article.id)
    assert stored is not None
    assert stored.published_date == datetime(2026, 2, 1, tzinfo=timezone.utc)
    assert stored.metadata["publication_date_provenance"] == (
        "assumed_resolution_explicit_source"
    )
    assert stored.metadata["publication_date_verified"] is False


@pytest.mark.asyncio
async def test_question_relevance_gate_rejects_unrelated_clean_article(
    tmp_path: Path,
) -> None:
    class IrrelevantRuntime(FakeRuntime):
        async def run_structured(
            self,
            name,
            instructions,
            user_input,
            output_type,
            max_turns=4,
        ):
            if output_type is ArticleRelevanceDraft:
                return ArticleRelevanceDraft(
                    relevant=False,
                    supports_evidence_need=False,
                    evidence_role="irrelevant",
                    reason="The article concerns an unrelated election.",
                ), AgentUsage(total_tokens=5, requests=1)
            return await super().run_structured(
                name,
                instructions,
                user_input,
                output_type,
                max_turns,
            )

    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "relevance-gate.db",
        runtime=IrrelevantRuntime(),
    )
    question = Question(
        id="relevance-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    article = Article(
        id="unrelated-article",
        title="Unrelated election result receives final certification",
        content="Substantive but unrelated election reporting. " * 20,
        url="https://example.test/unrelated",
        source="example.test",
        published_date=datetime(2024, 1, 15, tzinfo=timezone.utc),
        domain=Domain.POLITICS,
    )
    pipeline.db.save(Article, article)
    record = pipeline.quality.process_article(article)
    record.clean_markdown = article.content
    record.status = QualityStatus.COMPLETE
    pipeline.db.save(ArticleQualityRecord, record)

    accepted, rejected, usage = await pipeline._filter_question_relevant_articles(
        question,
        [record],
        ["outcome resolution support"],
    )

    assert accepted == []
    assert rejected[article.id][0] == "question_irrelevant"
    assert usage.total_tokens == 5
    stored = pipeline.db.get(ArticleQualityRecord, record.id)
    assert stored is not None
    decision = stored.metadata["question_relevance"][question.id]["decision"]
    assert decision["relevant"] is False


@pytest.mark.asyncio
async def test_question_relevance_failure_rejects_only_failed_article(
    tmp_path: Path,
) -> None:
    class FailingRelevanceRuntime(FakeRuntime):
        async def run_structured(
            self,
            name,
            instructions,
            user_input,
            output_type,
            max_turns=4,
        ):
            if output_type is ArticleRelevanceDraft:
                raise TimeoutError("relevance assessment timed out")
            return await super().run_structured(
                name,
                instructions,
                user_input,
                output_type,
                max_turns,
            )

    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "relevance-failure.db",
        runtime=FailingRelevanceRuntime(),
    )
    question = Question(
        id="relevance-failure-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    article = Article(
        id="relevance-timeout-article",
        title="Test organization publishes result",
        content="Substantive result reporting. " * 20,
        url="https://example.test/result",
        source="example.test",
        published_date=datetime(2024, 1, 15, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
    )
    pipeline.db.save(Article, article)
    record = pipeline.quality.process_article(article)
    record.clean_markdown = article.content
    record.status = QualityStatus.COMPLETE
    pipeline.db.save(ArticleQualityRecord, record)

    accepted, rejected, usage = await pipeline._filter_question_relevant_articles(
        question,
        [record],
        ["outcome resolution support"],
    )

    assert accepted == []
    assert rejected[article.id] == ["relevance_assessment_failed:TimeoutError"]
    assert usage.total_tokens == 0


@pytest.mark.asyncio
async def test_question_relevance_retries_cached_failure(tmp_path: Path) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "relevance-retry.db",
        runtime=FakeRuntime(),
    )
    question = Question(
        id="relevance-retry-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    article = Article(
        id="relevance-retry-article",
        title="Test organization publishes the resolved result",
        content="Substantive result reporting. " * 20,
        url="https://example.test/retry-result",
        source="example.test",
        published_date=datetime(2024, 1, 15, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
    )
    pipeline.db.save(Article, article)
    record = pipeline.quality.process_article(article)
    record.clean_markdown = article.content
    record.status = QualityStatus.COMPLETE
    record.metadata["question_relevance"] = {
        question.id: {
            "version": ARTICLE_RELEVANCE_VERSION,
            "model": pipeline.runtime.model_id,
            "error": "previous timeout",
        }
    }
    pipeline.db.save(ArticleQualityRecord, record)

    accepted, rejected, usage = await pipeline._filter_question_relevant_articles(
        question,
        [record],
        ["outcome resolution support"],
    )

    assert [item.id for item in accepted] == [record.id]
    assert rejected == {}
    assert usage.requests == 1
    stored = pipeline.db.get(ArticleQualityRecord, record.id)
    assert stored is not None
    assert "decision" in stored.metadata["question_relevance"][question.id]


@pytest.mark.asyncio
async def test_relevance_cache_reruns_when_publication_date_becomes_verified(
    tmp_path: Path,
) -> None:
    """A date recovered after the verdict must invalidate the cached verdict."""
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "relevance-datekey.db",
        runtime=FakeRuntime(),
    )
    question = Question(
        id="relevance-datekey-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    article = Article(
        id="relevance-datekey-article",
        title="Test organization publishes the resolved result",
        content="Substantive result reporting. " * 20,
        url="https://example.test/datekey-result",
        source="example.test",
        published_date=datetime(2024, 1, 15, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
        metadata={"publication_date_verified": True},
    )
    pipeline.db.save(Article, article)
    record = pipeline.quality.process_article(article)
    record.clean_markdown = article.content
    record.status = QualityStatus.COMPLETE
    # The stored verdict was reached while the date was still unverified.
    record.metadata["question_relevance"] = {
        question.id: {
            "version": ARTICLE_RELEVANCE_VERSION,
            "model": pipeline.runtime.model_id,
            "date_verified": False,
            "decision": {"is_relevant": False, "reason_codes": ["off_topic"]},
        }
    }
    pipeline.db.save(ArticleQualityRecord, record)

    accepted, _, usage = await pipeline._filter_question_relevant_articles(
        question,
        [record],
        ["outcome resolution support"],
    )

    assert usage.requests == 1
    assert [item.id for item in accepted] == [record.id]
    stored = pipeline.db.get(ArticleQualityRecord, record.id)
    assert stored is not None
    assert stored.metadata["question_relevance"][question.id]["date_verified"] is True

    # A second pass with the same state must now hit the cache.
    _, _, again = await pipeline._filter_question_relevant_articles(
        question,
        [pipeline.db.get(ArticleQualityRecord, record.id)],
        ["outcome resolution support"],
    )
    assert again.requests == 0


def test_assumed_publication_date_is_hidden_from_rendered_evidence(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "unknown-rendered-date.db",
        runtime=FakeRuntime(),
    )
    article = Article(
        id="unknown-date-article",
        title="Official result with no observable publication timestamp",
        content="The official body confirmed the resolved result. " * 20,
        url="https://example.test/official-result",
        source="example.test",
        published_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
        metadata={
            "publication_date_provenance": "assumed_resolution_missing_date",
            "publication_date_verified": False,
        },
    )
    pipeline.db.save(Article, article)
    record = pipeline.quality.process_article(article)
    record.clean_markdown = article.content
    record.status = QualityStatus.COMPLETE
    pipeline.db.save(ArticleQualityRecord, record)

    rendered = pipeline._render_evidence({"A01": record.id}, [record])

    assert rendered[0]["published_date"] is None
    assert rendered[0]["publication_date_verified"] is False


def test_archive_capture_timestamp_is_used_when_date_is_missing() -> None:
    question = Question(
        id="archive-date-question",
        question_text="Did the documented event occur before resolution?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        resolution_date=datetime(2026, 3, 2, tzinfo=timezone.utc),
        ground_truth=True,
    )

    published, provenance = ConstructionPipeline._publication_metadata(
        {
            "url": (
                "https://web.archive.org/web/20260821113426id_/"
                "https://example.test/article"
            )
        },
        question,
    )

    assert published == "2026-08-21T11:34:26+00:00"
    assert provenance == "archive_capture"


def test_search_plan_query_budget_is_deterministic(tmp_path: Path) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "query-budget.db",
        runtime=FakeRuntime(),
        max_search_queries_per_round=2,
    )
    plan = SearchPlanDraft(
        queries=[
            {"query": f"query {index}", "rationale": "coverage"}
            for index in range(4)
        ]
    )

    assert [item.query for item in pipeline._bounded_search_queries(plan)] == [
        "query 0",
        "query 1",
    ]


@pytest.mark.asyncio
async def test_constructs_question_evidence_and_graph_in_fresh_database(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "fresh.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    run = pipeline.db.get(PipelineRun, result.run_id)
    question = pipeline.db.get(Question, result.question_id)
    revision = pipeline.db.get(GraphRevision, result.graph_revision_id)
    events = pipeline.db.get_many(
        Event, filters={"extracted_for_question_id": result.question_id}
    )
    assert run is not None and run.status.value == "complete"
    assert question is not None and question.graph_built is True
    assert revision is not None and revision.status.value == "committed"
    assert revision.validation_results["graph_depth"] == 2
    assert revision.validation_results["total_event_count"] == 3
    assert run.model_configuration["requirements"]["min_articles"] == 3
    assert run.model_configuration["max_evidence_rounds"] == 3
    dossiers = pipeline.db.get_many(SearchDossier)
    assert dossiers[0].coverage_statistics["rounds_completed"] == 1
    assert result.article_count == 3
    assert result.event_count == 2
    assert len([item for item in events if not item.is_outcome]) == 2


@pytest.mark.asyncio
async def test_constructs_backward_artifacts_for_existing_question(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "existing.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )
    question = Question(
        id="existing-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="polymarket",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    pipeline.db.save(Question, question)

    result = await pipeline.run_question(question.id)

    stored = pipeline.db.get(Question, question.id)
    run = pipeline.db.get(PipelineRun, result.run_id)
    outcomes = [
        event
        for event in pipeline.db.get_many(
            Event, filters={"extracted_for_question_id": question.id}
        )
        if event.is_outcome
    ]
    hypotheses = pipeline.db.get_many(
        CausalHypothesis,
        filters={
            "discovered_by_question_ids__like": f'%"{question.id}"%'
        },
    )
    impacts = pipeline.db.get_many(
        EventOutcomeImpact,
        filters={"question_id": question.id},
    )
    assert result.question_id == question.id
    assert result.impact_count == 4
    assert stored is not None and stored.graph_built is True
    assert run is not None
    assert run.model_configuration["entrypoint"] == "existing_question"
    assert len(outcomes) == 2
    assert sum(bool(event.is_actual_outcome) for event in outcomes) == 1
    assert len(hypotheses) == 2
    assert len(impacts) == 4
    assert {impact.outcome_event_id for impact in impacts} == {
        outcome.id for outcome in outcomes
    }
    monitor = QuestionMonitorService(pipeline.db, pipeline.requirements)
    assert monitor.check_satisfaction(question.id).is_satisfied
    assert monitor.check_graph_satisfaction(question.id).is_satisfied


@pytest.mark.asyncio
async def test_existing_question_reuses_eligible_snapshots_before_search(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "existing-evidence.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )
    question = Question(
        id="existing-evidence-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="polymarket",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
        related_article_ids=["existing-article-0"],
    )
    pipeline.db.save(Question, question)
    for index in range(3):
        pipeline.db.save(
            Article,
            Article(
                id=f"existing-article-{index}",
                title=f"Existing evidence article {index}",
                content="Substantive existing evidence sentence. " * 20,
                url=f"https://source-{index}.example.test/existing/{index}",
                source=f"source-{index}.example.test",
                published_date=datetime(2024, 1, 10 + index, tzinfo=timezone.utc),
                domain=Domain.GENERAL,
                collected_for_question_id=question.id,
            ),
        )
    pipeline.db.save(
        Article,
        Article(
            id="post-resolution-article",
            title="Post resolution retrospective article",
            content="Substantive retrospective evidence sentence. " * 20,
            url="https://retrospective.example.test/existing/retrospective",
            source="retrospective.example.test",
            published_date=datetime(2024, 2, 2, tzinfo=timezone.utc),
            domain=Domain.GENERAL,
            collected_for_question_id=question.id,
        ),
    )

    result = await pipeline.run_question(question.id)

    dossier = pipeline.db.get_many(SearchDossier)[0]
    stored = pipeline.db.get(Question, question.id)
    assert result.article_count == 4
    assert stored is not None
    assert stored.related_article_ids == ["existing-article-0"]
    assert getattr(pipeline, "collection_rounds", 0) == 0
    assert "post-resolution-article" not in dossier.rejected_articles
    assert dossier.coverage_statistics["rounds"][0]["round"] == 0


@pytest.mark.asyncio
async def test_existing_question_batch_isolates_question_failures(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "batch.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )
    question = Question(
        id="batch-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="polymarket",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
    )
    pipeline.db.save(Question, question)

    result = await pipeline.run_questions(
        ["missing-question", question.id]
    )

    assert [item.question_id for item in result.processed] == [question.id]
    assert result.failed == [
        {
            "question_id": "missing-question",
            "error": "Question not found",
        }
    ]


def test_article_temporal_eligibility_uses_hindsight_reporting_window(
    tmp_path: Path,
) -> None:
    question = Question(
        id="temporal-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="test",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, 12, tzinfo=timezone.utc),
        ground_truth=True,
    )
    article = Article(
        id="article-after-resolution",
        title="Retrospective article",
        content="Substantive retrospective article content. " * 10,
        url="https://example.test/retrospective",
        source="example.test",
        published_date=datetime(2024, 2, 2, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
    )

    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "temporal-policy.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            hindsight_reporting_delay_days=30,
        ),
    )

    assert pipeline._article_is_temporally_eligible(article, question)
    article.published_date = datetime(2024, 3, 3, tzinfo=timezone.utc)
    assert not pipeline._article_is_temporally_eligible(article, question)


@pytest.mark.asyncio
async def test_polymarket_analysis_is_available_to_search_planning(
    monkeypatch,
) -> None:
    async def fake_history(token_ids, **kwargs):
        del kwargs
        return {token_ids[0]: [{"t": 1, "p": 0.4}]}

    def fake_analysis(history, **kwargs):
        del history, kwargs
        return {
            "turning_points": [{"timestamp": 1, "type": "peak"}],
            "lead_changes": [{"timestamp": 2, "direction": "above"}],
        }

    monkeypatch.setattr(
        "src.integrations.polymarket.get_price_history_for_market",
        fake_history,
    )
    monkeypatch.setattr(
        "src.integrations.polymarket.analyze_price_curve",
        fake_analysis,
    )
    pipeline = object.__new__(ConstructionPipeline)
    question = Question(
        id="market-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="polymarket",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
        metadata={"clob_token_ids": ["token-1"]},
    )

    result = await pipeline._market_analysis(question)

    assert result["turning_points"] == [{"timestamp": 1, "type": "peak"}]
    assert result["lead_changes"] == [
        {"timestamp": 2, "direction": "above"}
    ]


@pytest.mark.asyncio
async def test_repairs_undersized_explanation_before_graph_build(
    tmp_path: Path,
) -> None:
    runtime = RepairingFakeRuntime()
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "repair.db",
        runtime=runtime,
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    assert runtime.explanation_calls == 2
    assert result.event_count == 2


@pytest.mark.asyncio
async def test_canonicalizes_explanation_version_id_from_approved_alias(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "citation-repair.db",
        runtime=CitationRepairingFakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    explanation = pipeline.db.get_many(ExplanationArtifact)[0]
    dossier = pipeline.db.get(ApprovedEvidenceDossier, result.evidence_dossier_id)
    assert dossier is not None
    assert explanation.event_candidates[0].evidence_refs[0].article_version_id in (
        dossier.article_version_ids
    )


@pytest.mark.asyncio
async def test_graph_repair_receives_rejected_graph(
    tmp_path: Path,
) -> None:
    runtime = GraphRepairingFakeRuntime()
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "graph-repair.db",
        runtime=runtime,
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    assert runtime.graph_calls == 2
    assert result.impact_count == 4


@pytest.mark.asyncio
async def test_graph_repair_enforces_resolution_date_and_edge_order(
    tmp_path: Path,
) -> None:
    runtime = TemporalGraphRepairingFakeRuntime()
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "temporal-graph-repair.db",
        runtime=runtime,
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    assert runtime.graph_calls == 2
    assert result.event_count == 2


@pytest.mark.asyncio
async def test_graph_repair_enforces_complementary_binary_impacts(
    tmp_path: Path,
) -> None:
    runtime = ComplementRepairingFakeRuntime()
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "complement-graph-repair.db",
        runtime=runtime,
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )

    result = await pipeline.run("resolved test event")

    assert runtime.graph_calls == 2
    assert result.impact_count == 4


@pytest.mark.asyncio
async def test_terminal_graph_failure_is_visible_on_question(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "terminal-graph-failure.db",
        runtime=GraphRepairingFakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
        max_graph_repairs=0,
    )

    with pytest.raises(ArtifactValidationError, match="missing_outcome_impact"):
        await pipeline.run("resolved test event")

    question = pipeline.db.get_many(Question)[0]
    assert question.graph_built is False
    assert question.graph_build_error is not None
    assert "missing_outcome_impact" in question.graph_build_error


@pytest.mark.asyncio
async def test_collects_more_evidence_before_continuing(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "evidence-recovery.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=5,
            min_graph_events=3,
            min_graph_depth=2,
        ),
        max_evidence_rounds=2,
    )

    result = await pipeline.run("resolved test event")

    dossiers = pipeline.db.get_many(SearchDossier)
    assert result.article_count == 6
    assert pipeline.collection_rounds == 2
    assert dossiers[0].status.value == "validated"
    assert dossiers[0].coverage_statistics["rounds_completed"] == 2
    assert dossiers[0].coverage_statistics["rounds"][0][
        "missing_requirements"
    ] == ["articles (3 < 5)"]


@pytest.mark.asyncio
async def test_validated_adaptive_dossier_satisfies_legacy_monitor(
    tmp_path: Path,
) -> None:
    requirements = EvidenceSatisfactionConfig(
        min_articles=20,
        short_horizon_articles=8,
        min_graph_events=3,
        min_graph_depth=2,
    )
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "adaptive-monitor.db",
        runtime=FakeRuntime(),
        requirements=requirements,
    )

    result = await pipeline.run("resolved test event")

    monitor = QuestionMonitorService(pipeline.db, requirements)
    satisfaction = monitor.check_satisfaction(result.question_id)
    assert result.article_count == 9
    assert satisfaction.is_satisfied
    assert satisfaction.article_count == 9


@pytest.mark.asyncio
async def test_persists_exhausted_evidence_recovery(
    tmp_path: Path,
) -> None:
    pipeline = StalledConstructionPipeline(
        db_path=tmp_path / "evidence-exhausted.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
        max_evidence_rounds=2,
    )

    with pytest.raises(
        EvidenceAbstentionError,
        match="Evidence requirements not met after 2 collection rounds",
    ):
        await pipeline.run("resolved test event")

    dossiers = pipeline.db.get_many(SearchDossier)
    assert pipeline.collection_rounds == 2
    assert dossiers[0].status.value == "rejected"
    assert dossiers[0].unresolved_gaps == [
        "articles (1 < 3)",
        "unique_sources (1 < 3)",
        "verified_publication_dates (1 < 2)",
    ]
    run = pipeline.db.get_many(PipelineRun)[0]
    assert run.status.value == "needs_review"


@pytest.mark.asyncio
async def test_existing_question_batch_rebuilds_committed_graph_when_requested(
    tmp_path: Path,
) -> None:
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "batch-rebuild.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
    )
    question = Question(
        id="rebuild-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain=Domain.GENERAL,
        source="polymarket",
        difficulty=2,
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        ground_truth=True,
        graph_built=True,
    )
    pipeline.db.save(Question, question)

    skipped = await pipeline.run_questions([question.id])
    rebuilt = await pipeline.run_questions(
        [question.id],
        rebuild_existing=True,
    )

    assert skipped.processed == []
    assert skipped.skipped == [
        {"question_id": question.id, "reason": "Graph already built"}
    ]
    assert [item.question_id for item in rebuilt.processed] == [question.id]


def test_generated_question_draft_normalizes_common_domain_aliases() -> None:
    draft = GeneratedQuestionDraft(
        question_text="Did the central bank lower its target interest-rate range?",
        question_type="binary",
        domain="economics",
        difficulty=2,
        resolution_date=datetime(2025, 9, 17, tzinfo=timezone.utc),
        estimated_start_time=datetime(2025, 9, 1, tzinfo=timezone.utc),
        resolution_criteria="Resolve yes if the official decision lowers the range.",
        ground_truth="yes",
        resolution_reasoning="The official statement lowered the target range.",
    )

    question = ConstructionPipeline._question_from_draft(draft)

    assert draft.domain == Domain.FINANCE
    assert question.domain == Domain.FINANCE


def test_generated_question_draft_normalizes_common_question_type_aliases() -> None:
    draft = GeneratedQuestionDraft(
        question_text="Which semifinalist will win the continental tournament?",
        question_type="multiple_choice",
        domain="sports",
        difficulty=2,
        resolution_date=datetime(2024, 7, 15, tzinfo=timezone.utc),
        estimated_start_time=datetime(2024, 7, 11, tzinfo=timezone.utc),
        resolution_criteria="Resolve to the tournament champion.",
        ground_truth="Spain",
        resolution_reasoning="Spain won the final.",
        options=["Spain", "England", "France", "Netherlands"],
    )

    question = ConstructionPipeline._question_from_draft(draft)

    assert draft.question_type == QuestionType.MCQ
    assert question.question_type == QuestionType.MCQ


@pytest.mark.asyncio
async def test_batch_reports_evidence_abstention_separately(
    tmp_path: Path,
) -> None:
    pipeline = StalledConstructionPipeline(
        db_path=tmp_path / "batch-abstention.db",
        runtime=FakeRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
        ),
        max_evidence_rounds=1,
    )
    question = Question(
        id="resolved-question",
        question_text="Did the test organization publish the resolved result?",
        question_type="binary",
        domain="general",
        source="test",
        difficulty=2,
        resolution_date=datetime(2024, 2, 1, tzinfo=timezone.utc),
        estimated_start_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        ground_truth="yes",
        resolution_criteria="The official publication reports the result.",
    )
    pipeline.db.save(Question, question)

    result = await pipeline.run_questions([question.id])

    assert result.failed == []
    assert result.processed == []
    assert result.abstained[0]["question_id"] == question.id


class WithheldReadyRuntime(FakeRuntime):
    """Satisfy every named requirement while withholding the ready flag."""

    async def run_structured(self, *args, **kwargs):
        result = await super().run_structured(*args, **kwargs)
        output_type = next(
            (a for a in args if isinstance(a, type)), kwargs.get("output_type")
        )
        if output_type is CoverageAssessmentDraft:
            draft, usage = result
            return draft.model_copy(update={"ready": False}), usage
        return result


@pytest.mark.asyncio
async def test_relaxed_run_survives_a_withheld_ready_flag(tmp_path: Path) -> None:
    """A run told to ignore the ready flag must not die on an assertion.

    The 2026-09-23 smoke test collected enough evidence to clear every blocking
    requirement and then failed with an empty error, because a bare assert still
    demanded the assessor's ready flag.
    """
    pipeline = StubConstructionPipeline(
        db_path=tmp_path / "relaxed-ready.db",
        runtime=WithheldReadyRuntime(),
        requirements=EvidenceSatisfactionConfig(
            min_articles=3,
            min_graph_events=3,
            min_graph_depth=2,
            require_coverage_ready=False,
        ),
        max_evidence_rounds=2,
    )

    await pipeline.run("resolved test event")

    run = pipeline.db.get_many(PipelineRun)[0]
    assert run.status.value != "failed"
    dossier = pipeline.db.get_many(ApprovedEvidenceDossier)[0]
    assert dossier.readiness_decision == "ready_relaxed"
