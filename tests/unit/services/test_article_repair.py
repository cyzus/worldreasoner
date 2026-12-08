"""Tests for staged article-snapshot repair."""

from datetime import datetime, timezone
from typing import Optional

import pytest

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    ArticleRepairAction,
    ArticleRepairRecord,
    DatasetRepairRecord,
    DateLabel,
    Domain,
    EntityLabel,
    Event,
    EventEvidenceVerification,
    EventStatus,
    EventType,
    QualityStatus,
    RepairAction,
    SupportLabel,
)
from src.services.evidence_quality.article_repair import (
    ArticleRepairMappingService,
    ArticleRepairService,
)
from src.services.evidence_quality.service import EvidenceQualityService
from src.services.evidence_quality.orphan_citation import (
    OrphanCitationRoute,
    OrphanCitationService,
)
from src.tools.base.output_models import WebFetchOutput


class FakeFetcher:
    """Return one fixed replacement snapshot."""

    def __init__(self, output: WebFetchOutput) -> None:
        self.output = output

    async def fetch_snapshot_async(
        self,
        url: str,
        timeout: int = 30,
        timestamp: Optional[str] = None,
    ) -> WebFetchOutput:
        return self.output


class FakeSearcher:
    """Return fixed structured search results."""

    def __init__(self, results) -> None:
        self.results = results

    def search_structured(
        self,
        query: str,
        categories: Optional[str] = None,
        language: Optional[str] = None,
        page: Optional[int] = 1,
    ):
        return self.results


def _article(article_id: str, content: str, url: str = "https://example.com/a") -> Article:
    return Article(
        id=article_id,
        title="A sufficiently descriptive article title",
        content=content,
        url=url,
        source="Example",
        published_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        domain=Domain.GENERAL,
    )


@pytest.mark.asyncio
async def test_recrawl_stages_replacement_without_mutating_source(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    original = _article(
        "article-original",
        "Access denied. " * 20,
    )
    db.create_table(Article)
    db.save(Article, original)
    replacement_text = "\n\n".join(
        [
            "# A sufficiently descriptive article title",
            "The report documents the event with named entities and a clear date. "
            * 20,
        ]
    )
    fetcher = FakeFetcher(
        WebFetchOutput(
            url="https://example.com/a",
            title=None,
            content=replacement_text,
            metadata={"method": "test_fetch", "is_archived": False},
            success=True,
        )
    )
    service = ArticleRepairService(db, "v2.0", fetcher)
    quality = service.quality.process_article(original)

    attempt = await service.repair(original, quality, timeout=5)

    assert attempt.action == ArticleRepairAction.RECRAWL
    assert attempt.status == QualityStatus.COMPLETE
    assert attempt.replacement_article_id is not None
    assert db.get(Article, original.id).content == original.content
    replacement = db.get(Article, attempt.replacement_article_id)
    assert replacement is not None
    assert replacement.title == original.title
    assert replacement.metadata["replacement_for_article_id"] == original.id
    assert db.get_many(ArticleRepairRecord)[0].id == attempt.id


@pytest.mark.asyncio
async def test_failed_recrawl_records_terminal_attempt(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    original = _article("article-original", "Access denied. " * 20)
    db.create_table(Article)
    db.save(Article, original)
    fetcher = FakeFetcher(
        WebFetchOutput(
            url=original.url,
            title="",
            content="",
            metadata={},
            success=False,
            error="blocked",
        )
    )
    service = ArticleRepairService(db, "v2.0", fetcher)
    quality = service.quality.process_article(original)

    attempt = await service.repair(original, quality, timeout=5)

    assert attempt.action == ArticleRepairAction.DEFER_UNVERIFIABLE
    assert attempt.status == QualityStatus.FAILED
    assert attempt.replacement_article_id is None
    assert attempt.metadata["error"] == "blocked"


@pytest.mark.asyncio
async def test_source_discovery_stages_high_similarity_result(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    original = _article(
        "article-original",
        "Access denied. " * 20,
        url="https://old.example.com/story",
    )
    db.create_table(Article)
    db.save(Article, original)
    replacement_text = "The recovered report documents the event. " * 40
    service = ArticleRepairService(
        db,
        "v2.0",
        FakeFetcher(
            WebFetchOutput(
                url="https://new.example.com/story",
                title=original.title,
                content=replacement_text,
                metadata={"method": "test_fetch"},
                success=True,
            )
        ),
    )
    searcher = FakeSearcher(
        [
            {
                "title": original.title,
                "url": "https://new.example.com/story",
                "content": "",
                "publishedDate": None,
            }
        ]
    )

    attempt = await service.discover_replacement(
        original,
        searcher,
        timeout=5,
    )

    assert attempt.action == ArticleRepairAction.SOURCE_DISCOVERY
    assert attempt.status == QualityStatus.COMPLETE
    assert attempt.replacement_article_id is not None
    assert attempt.metadata["candidate_outcomes"][0]["title_similarity"] == 1.0


@pytest.mark.asyncio
async def test_source_discovery_defers_low_similarity_results(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    original = _article("article-original", "Access denied. " * 20)
    db.create_table(Article)
    db.save(Article, original)
    service = ArticleRepairService(
        db,
        "v2.0",
        FakeFetcher(
            WebFetchOutput(
                url="https://example.com/unrelated",
                title="An unrelated article about another subject",
                content="Unrelated content. " * 40,
                metadata={},
                success=True,
            )
        ),
    )
    searcher = FakeSearcher(
        [
            {
                "title": "An unrelated article about another subject",
                "url": "https://example.com/unrelated",
                "content": "",
                "publishedDate": None,
            }
        ]
    )

    attempt = await service.discover_replacement(
        original,
        searcher,
        timeout=5,
    )

    assert attempt.action == ArticleRepairAction.DEFER_UNVERIFIABLE
    assert attempt.status == QualityStatus.FAILED
    assert attempt.reason_codes == ["source_discovery_no_eligible_replacement"]


def test_apply_cleanup_approved_mapping_is_idempotent(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    for model in [Article, ArticleRepairRecord, Event]:
        db.create_table(model)
    original = _article("article-original", "Access denied. " * 20)
    replacement = _article(
        "article-replacement",
        "The report documents the named event and its date. " * 20,
    )
    event = Event(
        id="event-1",
        title="A sufficiently descriptive event title",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        occurred_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        status=EventStatus.OCCURRED,
        source_article_id=original.id,
        article_ids=[original.id],
    )
    for article in [original, replacement]:
        db.save(Article, article)
    db.save(Event, event)
    quality_service = EvidenceQualityService(db, "v2.0")
    quality = quality_service.process_article(replacement)
    quality.clean_markdown = replacement.content
    quality.cleaner_model = "cleaner-model"
    quality.status = QualityStatus.COMPLETE
    db.save(type(quality), quality)
    repair = ArticleRepairRecord(
        dataset_version="v2.0",
        source_article_id=original.id,
        replacement_article_id=replacement.id,
        action=ArticleRepairAction.RECRAWL,
        status=QualityStatus.COMPLETE,
        source_content_hash="source-hash",
        replacement_content_hash="replacement-hash",
    )
    db.save(ArticleRepairRecord, repair)
    service = ArticleRepairMappingService(db, "v2.0")

    applied = service.apply()
    repeated = service.apply()

    assert len(applied) == 1
    assert repeated == []
    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.source_article_id == replacement.id
    assert updated.article_ids == [replacement.id]
    assert updated.metadata["article_source_replacements"] == [
        {
            "source_article_id": original.id,
            "replacement_article_id": replacement.id,
            "article_repair_record_id": repair.id,
        }
    ]
    ledger = db.get_many(DatasetRepairRecord)
    assert len(ledger) == 1
    assert ledger[0].applied is True
    assert ledger[0].before["source_article_id"] == original.id
    assert ledger[0].after["source_article_id"] == replacement.id


def test_mapping_rejects_replacement_that_failed_cleanup(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    for model in [Article, ArticleRepairRecord, Event]:
        db.create_table(model)
    original = _article("article-original", "Access denied. " * 20)
    replacement = _article("article-replacement", "Wrong page. " * 20)
    event = Event(
        id="event-1",
        title="A sufficiently descriptive event title",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        status=EventStatus.OCCURRED,
        source_article_id=original.id,
        article_ids=[original.id],
    )
    for article in [original, replacement]:
        db.save(Article, article)
    db.save(Event, event)
    quality_service = EvidenceQualityService(db, "v2.0")
    quality = quality_service.process_article(replacement)
    quality.cleaner_model = "cleaner-model"
    quality.clean_markdown = ""
    quality.status = QualityStatus.NEEDS_REPAIR
    db.save(type(quality), quality)
    db.save(
        ArticleRepairRecord,
        ArticleRepairRecord(
            dataset_version="v2.0",
            source_article_id=original.id,
            replacement_article_id=replacement.id,
            action=ArticleRepairAction.RECRAWL,
            status=QualityStatus.COMPLETE,
            source_content_hash="source-hash",
            replacement_content_hash="replacement-hash",
        ),
    )

    service = ArticleRepairMappingService(db, "v2.0")

    assert service.plan() == []
    assert service.apply() == []


def _verification(
    event_id: str,
    article_id: str,
    action: RepairAction,
) -> EventEvidenceVerification:
    return EventEvidenceVerification(
        extraction_id="extraction-1",
        event_id=event_id,
        article_id=article_id,
        dataset_version="v2.0",
        support=SupportLabel.FULL,
        date_validity=DateLabel.CORRECT,
        entity_match=EntityLabel.CORRECT,
        action=action,
        confidence=0.9,
        model="verifier-model",
        prompt_version="event-evidence-verifier-v2",
    )


def test_orphan_citation_promotes_accepted_alternative(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    for model in [Article, Event, EventEvidenceVerification]:
        db.create_table(model)
    accepted = _article("article-accepted", "Supported report. " * 20)
    event = Event(
        id="event-1",
        title="A sufficiently descriptive event title",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        occurred_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        status=EventStatus.OCCURRED,
        source_article_id="article-missing",
        article_ids=["article-missing", accepted.id],
    )
    db.save(Article, accepted)
    db.save(Event, event)
    db.save(
        EventEvidenceVerification,
        _verification(event.id, accepted.id, RepairAction.ACCEPT),
    )

    service = OrphanCitationService(db, "v2.0")
    classified = service.classify()
    applied = service.apply_safe_repairs()

    assert classified[0]["route"] == (
        OrphanCitationRoute.SAFE_ACCEPTED_ALTERNATIVE.value
    )
    assert len(applied) == 1
    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.source_article_id == accepted.id
    assert updated.article_ids == [accepted.id]
    assert service.apply_safe_repairs() == []
    ledger = db.get_many(DatasetRepairRecord)
    assert len(ledger) == 1
    assert ledger[0].actor == "automated_orphan_citation_repair"


def test_terminal_orphan_recovery_removes_dangling_id_with_lineage(
    tmp_path,
) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    for model in [Article, Event, EventEvidenceVerification, DatasetRepairRecord]:
        db.create_table(model)
    event = Event(
        id="event-terminal",
        title="A sufficiently descriptive event title",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        occurred_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        status=EventStatus.OCCURRED,
        source_article_id="article-missing",
        article_ids=["article-missing"],
    )
    db.save(Event, event)
    service = OrphanCitationService(db, "v2.0")

    applied = service.apply_terminal_recoveries(
        "bounded_source_recovery_exhausted", actor="researcher"
    )

    assert len(applied) == 1
    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.source_article_id is None
    assert updated.article_ids == []
    assert applied[0]["after"]["metric_status"] == "excluded_missing_source"
    repair = db.get_many(DatasetRepairRecord)[0]
    assert repair.after["reason_codes"] == ["bounded_source_recovery_exhausted"]


def test_orphan_citation_routes_revision_and_recovery_without_mutation(
    tmp_path,
) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    for model in [Article, Event, EventEvidenceVerification]:
        db.create_table(model)
    revision_article = _article("article-revision", "Partial report. " * 20)
    db.save(Article, revision_article)
    revision_event = Event(
        id="event-revision",
        title="A sufficiently descriptive revision event",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        status=EventStatus.OCCURRED,
        source_article_id="article-missing-revision",
        article_ids=["article-missing-revision", revision_article.id],
    )
    recovery_event = Event(
        id="event-recovery",
        title="A sufficiently descriptive recovery event",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        status=EventStatus.OCCURRED,
        source_article_id="article-missing-recovery",
        article_ids=["article-missing-recovery"],
    )
    db.save(Event, revision_event)
    db.save(Event, recovery_event)
    db.save(
        EventEvidenceVerification,
        _verification(
            revision_event.id,
            revision_article.id,
            RepairAction.REVISE,
        ),
    )

    service = OrphanCitationService(db, "v2.0")
    routes = {item["event_id"]: item["route"] for item in service.classify()}

    assert routes == {
        revision_event.id: OrphanCitationRoute.REVISION_ALTERNATIVE.value,
        recovery_event.id: OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value,
    }
    assert service.safe_repair_plan() == []
    assert service.apply_safe_repairs() == []


@pytest.mark.asyncio
async def test_orphan_source_discovery_stages_event_specific_candidate(
    tmp_path,
) -> None:
    db = GenericDatabase(str(tmp_path / "repair.db"))
    event = Event(
        id="event-recovery",
        title="A sufficiently descriptive recovery event",
        description="A sufficiently detailed event description for validation.",
        event_type=EventType.DECISION,
        domain=Domain.GENERAL,
        occurred_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        status=EventStatus.OCCURRED,
        source_article_id="article-missing",
        article_ids=["article-missing"],
    )
    service = OrphanCitationService(db, "v2.0")
    db.save(Event, event)
    searcher = FakeSearcher(
        [
            {
                "title": "A report documenting the recovery event",
                "url": "https://news.example.com/recovery",
                "publishedDate": "2025-01-03T00:00:00Z",
            }
        ]
    )
    fetcher = FakeFetcher(
        WebFetchOutput(
            url="https://news.example.com/recovery",
            title="A report documenting the recovery event",
            content="The report documents named entities and the event date. " * 30,
            metadata={"method": "test"},
            success=True,
        )
    )

    outcome = await service.discover_event_source(
        event,
        searcher,
        fetcher,
        timeout=5,
    )

    assert outcome["status"] == "candidate_staged"
    article = db.get(Article, str(outcome["candidate_article_id"]))
    assert article is not None
    assert article.metadata["orphan_recovery_for_event_ids"] == [event.id]
    assert article.metadata["published_date_observed"] is True

    verification = _verification(event.id, article.id, RepairAction.ACCEPT)
    db.save(EventEvidenceVerification, verification)
    applied = service.apply_grounded_recoveries()

    assert len(applied) == 1
    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.source_article_id == article.id
    assert updated.article_ids == [article.id]
    assert service.apply_grounded_recoveries() == []


def test_orphan_source_search_requires_salient_event_overlap() -> None:
    event = Event(
        id="event-recovery",
        title="Novartis settles lawsuit",
        description="Novartis enters negotiations concerning a pharmaceutical claim.",
        event_type=EventType.DECISION,
        domain=Domain.BUSINESS,
        status=EventStatus.OCCURRED,
    )

    assert OrphanCitationService._salient_overlap(
        event,
        {
            "title": "Novartis reaches settlement in pharmaceutical lawsuit",
            "content": "",
        },
    ) == ["lawsuit", "novartis", "pharmaceutical"]
    assert OrphanCitationService._salient_overlap(
        event,
        {
            "title": "California State Bar settles exam vendor case",
            "content": "",
        },
    ) == []
