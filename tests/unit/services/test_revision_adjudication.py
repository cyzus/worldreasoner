"""Tests for independent KER event-revision adjudication."""

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Type

import pytest
from pydantic import BaseModel

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    ArticleQualityRecord,
    DatasetRepairRecord,
    DateLabel,
    Domain,
    EntityLabel,
    Event,
    EventEvidenceExtraction,
    EventEvidenceVerification,
    EventMetricEligibilityRecord,
    EventOutcomeImpact,
    EventStatus,
    EventType,
    ImpactDirection,
    MetricEligibilityStatus,
    QualityStatus,
    RepairAction,
    SupportLabel,
)
from src.services.evidence_quality.event_eligibility import EventEligibilityService
from src.services.evidence_quality.event_grounding import VERIFIER_PROMPT_VERSION
from src.services.evidence_quality.revision_adjudication import (
    EventRevisionAdjudicationService,
)
from src.services.evidence_quality.service import EvidenceQualityService


class FakeAdjudicator:
    model_name = "fake/revision-adjudicator"

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[BaseModel]] = None,
    ) -> Dict[str, Any]:
        if response_model and response_model.__name__ == "RevisionTitleResponse":
            return {"revised_title": "Agency proposes policy"}
        return {
            "decision": "approve_revision",
            "revised_title": "Agency proposes policy",
            "same_event_identity": True,
            "support": "full",
            "date_validity": "correct",
            "entity_match": "correct",
            "confidence": 0.97,
            "reason_codes": ["exact_passage_support"],
            "notes": "The minimal correction is fully supported.",
        }


@pytest.mark.asyncio
async def test_revision_title_is_generated_by_model() -> None:
    service = EventRevisionAdjudicationService(
        GenericDatabase(":memory:"), "v2.0", FakeAdjudicator()
    )

    title = await service.propose_title(
        "Agency announces policy",
        "The agency proposed the policy.",
    )

    assert title == "Agency proposes policy"


@pytest.mark.asyncio
async def test_high_confidence_revision_is_applied_and_becomes_eligible(
    tmp_path,
) -> None:
    db = GenericDatabase(str(tmp_path / "revision.db"))
    for model in (
        Article,
        ArticleQualityRecord,
        DatasetRepairRecord,
        Event,
        EventEvidenceExtraction,
        EventEvidenceVerification,
        EventMetricEligibilityRecord,
        EventOutcomeImpact,
    ):
        db.create_table(model)
    event = Event(
        id="event-1",
        title="Agency announces policy",
        description="The agency enacted the policy.",
        event_type=EventType.DECISION,
        domain=Domain.POLITICS,
        occurred_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
        status=EventStatus.OCCURRED,
        source_article_id="article-1",
        article_ids=["article-1"],
        extracted_for_question_id="question-1",
    )
    article = Article(
        id="article-1",
        title="Agency proposes policy",
        content="The agency proposed the policy on January 2, 2025. " * 20,
        source="Test News",
        published_date=datetime(2025, 1, 2, tzinfo=timezone.utc),
        domain=Domain.POLITICS,
        event_ids=[event.id],
    )
    db.save(Event, event)
    db.save(Article, article)
    EvidenceQualityService(db, "v2.0").process_article(article)
    extraction = EventEvidenceExtraction(
        event_id=event.id,
        article_id=article.id,
        dataset_version="v2.0",
        supporting_passages=[
            "The agency proposed the policy on January 2, 2025."
        ],
        date_passages=["on January 2, 2025"],
        proposed_title="Agency proposes policy",
        proposed_claim="The agency proposed the policy.",
        proposed_date="2025-01-02T00:00:00+00:00",
        all_passages_traceable=True,
        status=QualityStatus.COMPLETE,
        model="extractor",
        prompt_version="event-evidence-extractor-v1",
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
        confidence=0.95,
        model="verifier",
        prompt_version=VERIFIER_PROMPT_VERSION,
    )
    db.save(EventEvidenceVerification, verification)
    db.save(
        EventOutcomeImpact,
        EventOutcomeImpact(
            id="impact-1",
            event_id=event.id,
            outcome_event_id="outcome-1",
            question_id="question-1",
            impact_direction=ImpactDirection.POSITIVE,
            impact_magnitude=0.8,
            confidence=1.0,
            reasoning="The event materially changes the forecast.",
        ),
    )
    service = EventRevisionAdjudicationService(
        db, "v2.0", FakeAdjudicator()
    )
    candidate = service.ker_revision_candidates()[0]

    result = await service.adjudicate(
        candidate,
        confidence_threshold=0.9,
        apply_auto_approved=True,
        persist_non_applied=True,
    )

    assert result["applied"] is True
    updated = db.get(Event, event.id)
    assert updated is not None
    assert updated.title == "Agency proposes policy"
    assert updated.description == "The agency proposed the policy."
    assert updated.occurred_date == datetime(2025, 1, 2, tzinfo=timezone.utc)
    eligibility = EventEligibilityService(db, "v2.0").plan()[0]
    assert eligibility.status == MetricEligibilityStatus.ELIGIBLE_REPAIRED
    assert db.get_many(DatasetRepairRecord)[-1].applied is True
