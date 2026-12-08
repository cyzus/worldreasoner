"""Tests for deterministic event-level metric eligibility planning."""

from datetime import datetime, timezone

import pytest

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    DatasetRepairRecord,
    DateLabel,
    Domain,
    Event,
    EventEvidenceExtraction,
    EventEvidenceVerification,
    EventMetricEligibilityRecord,
    EventOutcomeImpact,
    EventStatus,
    EventType,
    ImpactDirection,
    MetricEligibilityStatus,
    EntityLabel,
    QualityStatus,
    RepairAction,
    SupportLabel,
)
from src.services.evidence_quality.event_eligibility import EventEligibilityService
from src.services.evidence_quality.event_grounding import VERIFIER_PROMPT_VERSION
from src.services.evidence_quality.orphan_citation import (
    OrphanCitationRoute,
    OrphanCitationService,
)
from src.services.evidence_quality.service import EvidenceQualityService


NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)


def _event(event_id: str, question_id: str, article_ids: list[str]) -> Event:
    return Event(
        id=event_id,
        title=f"Material development {event_id}",
        description="A sufficiently detailed event claim used for eligibility testing.",
        event_type=EventType.DECISION,
        domain=Domain.BUSINESS,
        occurred_date=NOW,
        status=EventStatus.OCCURRED,
        article_ids=article_ids,
        extracted_for_question_id=question_id,
    )


def _article(article_id: str, event_id: str) -> Article:
    return Article(
        id=article_id,
        title=f"Documented source article for {event_id}",
        content="This is a complete source article. " * 20,
        source="Test News",
        published_date=NOW,
        domain=Domain.BUSINESS,
        event_ids=[event_id],
    )


def _impact(event_id: str, question_id: str, magnitude: float) -> EventOutcomeImpact:
    return EventOutcomeImpact(
        id=f"impact-{event_id}",
        event_id=event_id,
        outcome_event_id=f"outcome-{question_id}",
        question_id=question_id,
        impact_direction=ImpactDirection.POSITIVE,
        impact_magnitude=magnitude,
        confidence=1.0,
        reasoning="The event materially affects the outcome likelihood.",
    )


def _accepted(event_id: str, article_id: str) -> EventEvidenceVerification:
    return EventEvidenceVerification(
        extraction_id=f"extraction-{event_id}",
        event_id=event_id,
        article_id=article_id,
        dataset_version="v2.0",
        support=SupportLabel.FULL,
        date_validity=DateLabel.CORRECT,
        entity_match=EntityLabel.CORRECT,
        action=RepairAction.ACCEPT,
        confidence=0.95,
        model="verifier",
        prompt_version=VERIFIER_PROMPT_VERSION,
    )


def _prepare_db(db: GenericDatabase) -> None:
    for model in (
        Article,
        Event,
        EventEvidenceExtraction,
        EventEvidenceVerification,
        EventMetricEligibilityRecord,
        EventOutcomeImpact,
    ):
        db.create_table(model)


def test_plan_marks_accepted_source_eligible_and_matches_key_event_rule(
    test_db_path,
) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    accepted_event = _event("event-accepted", "question-1", ["article-1"])
    missing_event = _event("event-missing", "question-1", [])
    article = _article("article-1", accepted_event.id)
    db.save(Event, accepted_event)
    db.save(Event, missing_event)
    db.save(Article, article)
    db.save(EventOutcomeImpact, _impact(accepted_event.id, "question-1", 0.80))
    db.save(EventOutcomeImpact, _impact(missing_event.id, "question-1", 0.40))
    EvidenceQualityService(db, "v2.0").process_article(article)
    db.save(EventEvidenceVerification, _accepted(accepted_event.id, article.id))

    records = EventEligibilityService(db, "v2.0").plan()
    by_id = {item.event_id: item for item in records}

    assert by_id[accepted_event.id].status == MetricEligibilityStatus.ELIGIBLE
    assert by_id[accepted_event.id].is_key_event is True
    assert by_id[accepted_event.id].key_event_rank == 1
    assert by_id[missing_event.id].status == (
        MetricEligibilityStatus.EXCLUDED_MISSING_SOURCE
    )
    assert by_id[missing_event.id].is_key_event is True
    assert by_id[missing_event.id].key_event_rank == 2


def test_prioritized_recovery_queue_places_ker_event_first(test_db_path) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    key_event = _event("event-key", "question-1", ["missing-key-article"])
    other_event = _event("event-other", "question-1", ["missing-other-article"])
    db.save(Event, key_event)
    db.save(Event, other_event)
    db.save(EventOutcomeImpact, _impact(key_event.id, "question-1", 0.90))
    db.save(EventOutcomeImpact, _impact(other_event.id, "question-1", 0.10))

    service = EventEligibilityService(db, "v2.0")
    records = service.plan()
    revisions, recoveries = service.prioritized_orphan_queues(records)

    assert revisions == []
    assert [item["event_id"] for item in recoveries] == [
        key_event.id,
        other_event.id,
    ]
    assert recoveries[0]["is_key_event"] is True
    assert recoveries[1]["is_key_event"] is False


def test_apply_appends_eligibility_records(test_db_path) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    db.save(Event, _event("event-missing", "question-1", []))
    service = EventEligibilityService(db, "v2.0")

    records = service.plan()
    service.apply(records)

    stored = db.get_many(EventMetricEligibilityRecord)
    assert len(stored) == 1
    assert stored[0].status == MetricEligibilityStatus.EXCLUDED_MISSING_SOURCE


def test_apply_approved_revision_removes_orphan_and_records_human_acceptance(
    test_db_path,
) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event(
        "event-revision",
        "question-1",
        ["missing-article", "existing-article"],
    )
    article = _article("existing-article", event.id)
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=["This is a complete source article."],
        proposed_claim="A corrected and fully supported event description for testing.",
        proposed_date="2025-01-02T00:00:00+00:00",
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="extractor-v1",
    )
    db.save(EventEvidenceExtraction, extraction)
    verification = EventEvidenceVerification(
        extraction_id=extraction.id,
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        support=SupportLabel.PARTIAL,
        date_validity=DateLabel.INCORRECT,
        entity_match=EntityLabel.CORRECT,
        action=RepairAction.REVISE,
        confidence=0.9,
        model="verifier",
        prompt_version=VERIFIER_PROMPT_VERSION,
    )
    db.save(EventEvidenceVerification, verification)
    service = EventEligibilityService(db, "v2.0")
    operations = service.plan_revision_adjudication(
        [
            {
                "event_id": event.id,
                "decision": "approve_revision",
                "revised_title": "Corrected supported event title",
                "revised_claim": extraction.proposed_claim or "",
                "revised_date": extraction.proposed_date or "",
                "date_certainty": "exact",
                "note": "Source supports the corrected claim.",
            }
        ]
    )

    result = service.apply_revision_adjudication(operations, actor="researcher")

    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.title == "Corrected supported event title"
    assert updated.description == extraction.proposed_claim
    assert updated.occurred_date == datetime(2025, 1, 2, tzinfo=timezone.utc)
    assert updated.metadata["date_certainty"] == "exact"
    assert updated.article_ids == [article.id]
    assert result["validation_pairs"][0]["pair_id"] == (
        f"{event.id}::{article.id}"
    )
    repairs = db.get_many(DatasetRepairRecord)
    assert len(repairs) == 1
    assert repairs[0].applied is True
    accepted = [
        item
        for item in db.get_many(EventEvidenceVerification)
        if item.action == RepairAction.ACCEPT
    ]
    assert len(accepted) == 1
    assert accepted[0].model == "human_researcher"
    assert service.plan()[0].status == MetricEligibilityStatus.ELIGIBLE_REPAIRED


def test_plan_rejects_approved_revision_that_changes_nothing(test_db_path) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event(
        "event-noop-revision",
        "question-1",
        ["missing-article", "existing-article"],
    )
    article = _article("existing-article", event.id)
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=["This is a complete source article."],
        proposed_claim=None,
        proposed_date=None,
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="extractor-v1",
    )
    db.save(EventEvidenceExtraction, extraction)
    db.save(
        EventEvidenceVerification,
        EventEvidenceVerification(
            extraction_id=extraction.id,
            event_id=event.id,
            article_id=article.id,
            dataset_version="v2.0",
            support=SupportLabel.PARTIAL,
            date_validity=DateLabel.CORRECT,
            entity_match=EntityLabel.CORRECT,
            action=RepairAction.REVISE,
            confidence=0.9,
            model="verifier",
            prompt_version=VERIFIER_PROMPT_VERSION,
        ),
    )

    with pytest.raises(ValueError, match="does not change title, claim, or date"):
        EventEligibilityService(db, "v2.0").plan_revision_adjudication(
            [
                    {
                        "event_id": event.id,
                        "decision": "approve_revision",
                        "revised_title": event.title,
                        "revised_claim": event.description,
                    "revised_date": event.occurred_date.isoformat(),
                    "note": "The proposal did not correct the conflict.",
                }
            ]
        )


def test_needs_source_decision_persists_recovery_route(test_db_path) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event(
        "event-needs-source",
        "question-1",
        ["missing-article", "existing-article"],
    )
    article = _article("existing-article", event.id)
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=["This is a complete source article."],
        proposed_claim="A proposed revision that requires a better source.",
        proposed_date="2025-01-02T00:00:00+00:00",
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="extractor-v1",
    )
    db.save(EventEvidenceExtraction, extraction)
    verification = EventEvidenceVerification(
        extraction_id=extraction.id,
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        support=SupportLabel.PARTIAL,
        date_validity=DateLabel.INCORRECT,
        entity_match=EntityLabel.CORRECT,
        action=RepairAction.REVISE,
        confidence=0.9,
        model="verifier",
        prompt_version=VERIFIER_PROMPT_VERSION,
    )
    db.save(EventEvidenceVerification, verification)
    service = EventEligibilityService(db, "v2.0")
    operations = service.plan_revision_adjudication(
        [
            {
                "event_id": event.id,
                "decision": "needs_source",
                "note": "The available passage does not resolve the date.",
            }
        ]
    )

    result = service.apply_revision_adjudication(operations, actor="researcher")

    assert len(result["recovery_items"]) == 1
    routes = OrphanCitationService(db, "v2.0").classify()
    assert routes[0]["route"] == OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value
    repairs = db.get_many(DatasetRepairRecord)
    assert repairs[-1].after["review_decision"] == "needs_source"


def test_unverifiable_date_is_terminally_excluded_without_deleting_event(
    test_db_path,
) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event(
        "event-unclear-date",
        "question-1",
        ["missing-article", "existing-article"],
    )
    article = _article("existing-article", event.id)
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=["This is a complete source article."],
        proposed_claim="A source-supported event with unresolved timing.",
        proposed_date=None,
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="extractor-v1",
    )
    db.save(EventEvidenceExtraction, extraction)
    verification = EventEvidenceVerification(
        extraction_id=extraction.id,
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        support=SupportLabel.PARTIAL,
        date_validity=DateLabel.UNCLEAR,
        entity_match=EntityLabel.CORRECT,
        action=RepairAction.REVISE,
        confidence=0.9,
        model="verifier",
        prompt_version=VERIFIER_PROMPT_VERSION,
    )
    db.save(EventEvidenceVerification, verification)
    service = EventEligibilityService(db, "v2.0")

    operations = service.plan_revision_adjudication(
        [
            {
                "event_id": event.id,
                "decision": "exclude_date_unverifiable",
                "date_certainty": "unclear",
                "note": "The source does not establish an occurrence date.",
            }
        ]
    )
    service.apply_revision_adjudication(operations, actor="researcher")

    assert db.get(Event, event.id) is not None
    stored = db.get_many(EventMetricEligibilityRecord)
    assert stored[-1].status == MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE
    assert stored[-1].reason_codes == ["human_insufficient_date_precision"]
    repairs = db.get_many(DatasetRepairRecord)
    assert repairs[-1].after["metric_status"] == "excluded_unverifiable"


def test_terminal_source_recovery_overrides_pending_status(test_db_path) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event("event-terminal", "question-1", ["missing-article"])
    db.save(Event, event)
    recovery = OrphanCitationService(db, "v2.0")
    recovery.apply_terminal_recoveries(
        "bounded_source_recovery_exhausted", actor="researcher"
    )

    records = EventEligibilityService(db, "v2.0").plan()

    assert len(records) == 1
    assert records[0].status == MetricEligibilityStatus.EXCLUDED_MISSING_SOURCE
    assert records[0].reason_codes == ["bounded_source_recovery_exhausted"]


def test_finalize_pending_terminally_excludes_unresolved_event(
    test_db_path,
) -> None:
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    event = _event("event-pending", "question-1", ["article-1"])
    article = _article("article-1", event.id)
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=["This is a complete source article."],
        proposed_title="Supported corrected event title",
        proposed_claim="A corrected event claim supported by the article.",
        proposed_date="2025-01-02T00:00:00+00:00",
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="extractor-v1",
    )
    db.save(EventEvidenceExtraction, extraction)
    db.save(
        EventEvidenceVerification,
        EventEvidenceVerification(
            extraction_id=extraction.id,
            event_id=event.id,
            article_id=article.id,
            dataset_version="v2.0",
            support=SupportLabel.PARTIAL,
            date_validity=DateLabel.INCORRECT,
            entity_match=EntityLabel.CORRECT,
            action=RepairAction.REVISE,
            confidence=0.9,
            model="verifier",
            prompt_version=VERIFIER_PROMPT_VERSION,
        ),
    )
    service = EventEligibilityService(db, "v2.0")

    operations = service.finalize_pending(actor="release", apply=True)

    assert len(operations) == 1
    assert db.get(Event, event.id) is not None
    record = service.plan()[0]
    assert record.status == MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE
    assert record.reason_codes == ["pending_revision_excluded_at_freeze"]


def test_a_verified_event_outranks_a_higher_scoring_unverified_one(
    test_db_path,
) -> None:
    """A key-event slot must not go to evidence that failed verification."""
    db = GenericDatabase(str(test_db_path))
    _prepare_db(db)
    accepted_event = _event("event-accepted", "question-1", ["article-1"])
    missing_event = _event("event-missing", "question-1", [])
    article = _article("article-1", accepted_event.id)
    db.save(Event, accepted_event)
    db.save(Event, missing_event)
    db.save(Article, article)
    # The unverifiable event scores higher for impact, and used to win on that
    # alone.
    db.save(EventOutcomeImpact, _impact(accepted_event.id, "question-1", 0.40))
    db.save(EventOutcomeImpact, _impact(missing_event.id, "question-1", 0.90))
    EvidenceQualityService(db, "v2.0").process_article(article)
    db.save(EventEvidenceVerification, _accepted(accepted_event.id, article.id))

    by_id = {
        item.event_id: item for item in EventEligibilityService(db, "v2.0").plan()
    }

    assert by_id[accepted_event.id].key_event_rank == 1
    assert by_id[missing_event.id].key_event_rank == 2
    # Still flagged, because the recovery queue uses the flag to decide what is
    # worth repairing first.
    assert by_id[missing_event.id].is_key_event is True
