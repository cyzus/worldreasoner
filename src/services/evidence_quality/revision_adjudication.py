"""Independent adjudication and conservative application of event revisions."""

import json
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    DatasetRepairRecord,
    DateLabel,
    EntityLabel,
    Event,
    EventEvidenceExtraction,
    EventEvidenceVerification,
    MetricEligibilityStatus,
    RepairAction,
    ReviewStatus,
    SupportLabel,
)
from src.services.evidence_quality.event_eligibility import EventEligibilityService
from src.services.evidence_quality.event_grounding import (
    REVISION_ADJUDICATOR_VERSION,
    TERMINAL_VALIDATION_VERSION,
    TRACEABILITY_VERSION,
    VERIFIER_PROMPT_VERSION,
)
from src.services.evidence_quality.llm_client import StructuredLLM


class RevisionAdjudicationResponse(BaseModel):
    """Structured independent decision about one proposed event revision."""

    decision: Literal["approve_revision", "needs_human", "reject_revision"]
    revised_title: str = Field(min_length=5, max_length=300)
    same_event_identity: bool
    support: SupportLabel
    date_validity: DateLabel
    entity_match: EntityLabel
    confidence: float = Field(ge=0.0, le=1.0)
    reason_codes: List[str] = Field(default_factory=list)
    notes: Optional[str] = None


class RevisionTitleResponse(BaseModel):
    """Concise model-generated title for one supported revision claim."""

    revised_title: str = Field(min_length=5, max_length=160)


class EventRevisionAdjudicationService:
    """Resolve KER revision proposals using exact evidence and strict consensus."""

    def __init__(
        self,
        db: GenericDatabase,
        dataset_version: str,
        adjudicator: Optional[StructuredLLM],
    ) -> None:
        self.db = db
        self.dataset_version = dataset_version
        self.adjudicator = adjudicator

    async def propose_title(self, current_title: str, proposed_claim: str) -> str:
        """Generate a concise title without introducing new factual content."""
        if self.adjudicator is None:
            raise RuntimeError("Revision title generation requires an LLM")
        payload = await self.adjudicator.complete_json(
            system_prompt=(
                "Write a concise event title for the supplied supported event "
                "claim. Preserve material entities, actions, dates, and numbers; "
                "do not add facts or causal interpretation. Prefer 6-14 words. "
                "Return JSON only."
            ),
            user_prompt=json.dumps(
                {
                    "current_title": current_title,
                    "supported_revision_claim": proposed_claim,
                    "response_schema": RevisionTitleResponse.model_json_schema(),
                },
                ensure_ascii=True,
            ),
            response_model=RevisionTitleResponse,
        )
        return RevisionTitleResponse.model_validate(payload).revised_title.strip()

    def ker_revision_candidates(self) -> List[Dict[str, object]]:
        """Return one deterministic proposal bundle per pending KER event."""
        eligibility = EventEligibilityService(self.db, self.dataset_version).plan()
        eligibility_by_event = {record.event_id: record for record in eligibility}
        target_ids = {
            record.event_id
            for record in eligibility
            if record.is_key_event
            and record.status == MetricEligibilityStatus.PENDING_REVISION
        }
        events = {
            event.id: event
            for event in self.db.get_many(Event)
            if event.id in target_ids
        }
        articles = {article.id: article for article in self.db.get_many(Article)}
        extractions = {
            item.id: item for item in self.db.get_many(EventEvidenceExtraction)
        }
        latest = self._latest_verifications(target_ids)
        by_event: Dict[str, List[EventEvidenceVerification]] = {}
        for verification in latest.values():
            if verification.action == RepairAction.REVISE:
                by_event.setdefault(verification.event_id, []).append(verification)

        candidates: List[Dict[str, object]] = []
        for event_id in sorted(target_ids):
            event = events[event_id]
            proposals = []
            for verification in by_event.get(event_id, []):
                extraction = extractions.get(verification.extraction_id)
                article = articles.get(verification.article_id)
                if extraction is None or article is None:
                    continue
                claim = extraction.proposed_claim or event.description
                date = extraction.proposed_date or (
                    event.occurred_date.isoformat() if event.occurred_date else None
                )
                proposals.append(
                    {
                        "verification": verification,
                        "extraction": extraction,
                        "article": article,
                        "title": extraction.proposed_title,
                        "claim": claim,
                        "date": date,
                        "signature": (extraction.proposed_title, claim.strip(), date),
                    }
                )
            signatures = {item["signature"] for item in proposals}
            selected = max(
                proposals,
                key=lambda item: (
                    item["verification"].confidence,
                    item["verification"].created_at,
                ),
                default=None,
            )
            candidates.append(
                {
                    "event": event,
                    "selected": selected,
                    "proposal_count": len(proposals),
                    "conflicting_proposals": len(signatures) > 1,
                    "eligibility": eligibility_by_event[event_id],
                }
            )
        return candidates

    @staticmethod
    def queue_item(candidate: Dict[str, object]) -> Dict[str, object]:
        """Serialize one candidate for the existing researcher review interface."""
        event = candidate["event"]
        selected = candidate["selected"]
        eligibility = candidate["eligibility"]
        if not isinstance(event, Event):
            raise TypeError("Revision candidate is missing its event")
        verification = selected.get("verification") if selected else None
        article = selected.get("article") if selected else None
        return {
            "event_id": event.id,
            "question_id": event.extracted_for_question_id,
            "domain": event.domain.value,
            "event_title": event.title,
            "event_description": event.description,
            "occurred_date": (
                event.occurred_date.isoformat() if event.occurred_date else None
            ),
            "selected_article_id": (
                article.id if isinstance(article, Article) else None
            ),
            "verification_id": (
                verification.id
                if isinstance(verification, EventEvidenceVerification)
                else None
            ),
            "proposed_title": selected.get("title") if selected else None,
            "proposed_claim": selected.get("claim") if selected else None,
            "proposed_date": selected.get("date") if selected else None,
            "proposal_count": candidate["proposal_count"],
            "conflicting_proposals": candidate["conflicting_proposals"],
            "is_key_event": True,
            "key_event_score": eligibility.key_event_score,
            "key_event_rank": eligibility.key_event_rank,
        }

    async def adjudicate(
        self,
        candidate: Dict[str, object],
        confidence_threshold: float,
        apply_auto_approved: bool,
        persist_non_applied: bool = False,
    ) -> Dict[str, object]:
        """Adjudicate one proposal and optionally apply strict approvals."""
        event = candidate["event"]
        if self.adjudicator is None:
            raise RuntimeError("Revision adjudication requires an LLM")
        selected = candidate["selected"]
        if not isinstance(event, Event):
            raise TypeError("Revision candidate is missing its event")
        if selected is None or candidate["conflicting_proposals"]:
            return self._record_non_applied(
                event,
                selected,
                decision="needs_human",
                reason_codes=[
                    "conflicting_revision_proposals"
                    if candidate["conflicting_proposals"]
                    else "missing_revision_proposal"
                ],
                notes="No unique revision can be adjudicated automatically.",
                persist=persist_non_applied,
            )
        extraction = selected["extraction"]
        verification = selected["verification"]
        article = selected["article"]
        if not isinstance(extraction, EventEvidenceExtraction):
            raise TypeError("Revision candidate is missing its extraction")
        if not isinstance(verification, EventEvidenceVerification):
            raise TypeError("Revision candidate is missing its verification")
        if not isinstance(article, Article):
            raise TypeError("Revision candidate is missing its article")
        proposed_claim = str(selected["claim"])
        proposed_date = selected["date"]
        response = RevisionAdjudicationResponse.model_validate(
            await self.adjudicator.complete_json(
                system_prompt=self._system_prompt(),
                user_prompt=self._user_prompt(
                    event,
                    article,
                    extraction,
                    proposed_claim,
                    str(proposed_date) if proposed_date else None,
                ),
                response_model=RevisionAdjudicationResponse,
            )
        )
        auto_approved = self._is_auto_approved(
            response,
            extraction,
            event,
            proposed_claim,
            str(proposed_date) if proposed_date else None,
            confidence_threshold,
        )
        if apply_auto_approved and auto_approved:
            return self._apply_approved(
                event,
                article,
                extraction,
                verification,
                response.revised_title,
                proposed_claim,
                str(proposed_date) if proposed_date else None,
                response,
            )
        return self._record_non_applied(
            event,
            selected,
            decision=response.decision,
            reason_codes=response.reason_codes,
            notes=response.notes,
            response=response,
            auto_approved=auto_approved,
            persist=persist_non_applied,
        )

    def _apply_approved(
        self,
        event: Event,
        article: Article,
        extraction: EventEvidenceExtraction,
        prior_verification: EventEvidenceVerification,
        proposed_title: str,
        proposed_claim: str,
        proposed_date: Optional[str],
        response: RevisionAdjudicationResponse,
    ) -> Dict[str, object]:
        before = {
            "title": event.title,
            "description": event.description,
            "occurred_date": (
                event.occurred_date.isoformat() if event.occurred_date else None
            ),
            "source_article_id": event.source_article_id,
            "article_ids": list(event.article_ids),
        }
        event.title = proposed_title
        event.description = proposed_claim
        event.occurred_date = self._parse_datetime(proposed_date)
        event.metadata = {
            **event.metadata,
            "date_certainty": (
                "exact"
                if response.date_validity == DateLabel.CORRECT
                else "approximate"
            ),
        }
        event.review_status = ReviewStatus.REVISED
        event.review_note = "Independent evidence revision adjudication approved."
        event.updated_at = datetime.now(timezone.utc)
        accepted = EventEvidenceVerification(
            extraction_id=extraction.id,
            event_id=event.id,
            article_id=article.id,
            dataset_version=self.dataset_version,
            support=response.support,
            date_validity=response.date_validity,
            entity_match=response.entity_match,
            action=RepairAction.ACCEPT,
            confidence=response.confidence,
            reason_codes=["revision_adjudication_approved", *response.reason_codes],
            notes=response.notes,
            model=self.adjudicator.model_name,
            prompt_version=REVISION_ADJUDICATOR_VERSION,
        )
        after = {
            "title": event.title,
            "description": event.description,
            "occurred_date": (
                event.occurred_date.isoformat() if event.occurred_date else None
            ),
            "adjudication": response.model_dump(mode="json"),
        }
        repair = DatasetRepairRecord(
            dataset_version=self.dataset_version,
            event_id=event.id,
            action=RepairAction.REVISE,
            extraction_id=extraction.id,
            verification_id=accepted.id,
            before=before,
            after=after,
            applied=True,
            actor=f"model_revision_adjudicator:{self.adjudicator.model_name}",
        )
        with self.db.batch():
            self.db.save(Event, event)
            self.db.save(EventEvidenceVerification, accepted)
            self.db.save(DatasetRepairRecord, repair)
        return {
            "event_id": event.id,
            "article_id": article.id,
            "decision": response.decision,
            "revised_title": response.revised_title,
            "proposed_claim": proposed_claim,
            "proposed_date": proposed_date,
            "support": response.support.value,
            "date_validity": response.date_validity.value,
            "entity_match": response.entity_match.value,
            "same_event_identity": response.same_event_identity,
            "auto_approved": True,
            "applied": True,
            "confidence": response.confidence,
            "prior_verification_id": prior_verification.id,
            "accepted_verification_id": accepted.id,
            "repair_record_id": repair.id,
            "reason_codes": response.reason_codes,
        }

    def _record_non_applied(
        self,
        event: Event,
        selected: Optional[Dict[str, object]],
        decision: str,
        reason_codes: List[str],
        notes: Optional[str],
        response: Optional[RevisionAdjudicationResponse] = None,
        auto_approved: bool = False,
        persist: bool = False,
    ) -> Dict[str, object]:
        extraction = selected.get("extraction") if selected else None
        verification = selected.get("verification") if selected else None
        article = selected.get("article") if selected else None
        after = {
            "title": (
                response.revised_title
                if response
                else selected.get("title") if selected else None
            ),
            "description": selected.get("claim") if selected else None,
            "occurred_date": selected.get("date") if selected else None,
            "adjudication": (
                response.model_dump(mode="json")
                if response
                else {
                    "decision": decision,
                    "reason_codes": reason_codes,
                    "notes": notes,
                }
            ),
        }
        action = {
            "approve_revision": RepairAction.REVISE,
            "reject_revision": RepairAction.REJECT,
            "needs_human": RepairAction.DEFER_UNVERIFIABLE,
        }[decision]
        record = DatasetRepairRecord(
            dataset_version=self.dataset_version,
            event_id=event.id,
            action=action,
            extraction_id=extraction.id if isinstance(extraction, EventEvidenceExtraction) else None,
            verification_id=(
                verification.id
                if isinstance(verification, EventEvidenceVerification)
                else None
            ),
            before={
                "title": event.title,
                "description": event.description,
                "occurred_date": (
                    event.occurred_date.isoformat() if event.occurred_date else None
                ),
                "source_article_id": article.id if isinstance(article, Article) else None,
            },
            after=after,
            applied=False,
            actor=f"model_revision_adjudicator:{self.adjudicator.model_name}",
        )
        if persist:
            self.db.save(DatasetRepairRecord, record)
        return {
            "event_id": event.id,
            "article_id": article.id if isinstance(article, Article) else None,
            "decision": decision,
            "revised_title": response.revised_title if response else None,
            "proposed_claim": selected.get("claim") if selected else None,
            "proposed_date": selected.get("date") if selected else None,
            "support": response.support.value if response else None,
            "date_validity": response.date_validity.value if response else None,
            "entity_match": response.entity_match.value if response else None,
            "same_event_identity": response.same_event_identity if response else None,
            "auto_approved": auto_approved,
            "applied": False,
            "confidence": response.confidence if response else 0.0,
            "repair_record_id": record.id if persist else None,
            "reason_codes": reason_codes,
        }

    @staticmethod
    def _is_auto_approved(
        response: RevisionAdjudicationResponse,
        extraction: EventEvidenceExtraction,
        event: Event,
        proposed_claim: str,
        proposed_date: Optional[str],
        confidence_threshold: float,
    ) -> bool:
        date_changed = proposed_date != (
            event.occurred_date.isoformat() if event.occurred_date else None
        )
        changed = proposed_claim != event.description or date_changed
        return bool(
            changed
            and extraction.all_passages_traceable
            and response.decision == "approve_revision"
            and response.same_event_identity
            and response.support == SupportLabel.FULL
            and response.entity_match == EntityLabel.CORRECT
            and response.date_validity
            in {DateLabel.CORRECT, DateLabel.NEAR_MATCH}
            and response.confidence >= confidence_threshold
        )

    def _latest_verifications(
        self, event_ids: set[str]
    ) -> Dict[tuple[str, str], EventEvidenceVerification]:
        versions = {
            VERIFIER_PROMPT_VERSION,
            TRACEABILITY_VERSION,
            TERMINAL_VALIDATION_VERSION,
            REVISION_ADJUDICATOR_VERSION,
        }
        latest: Dict[tuple[str, str], EventEvidenceVerification] = {}
        for item in self.db.get_many(EventEvidenceVerification):
            if (
                item.event_id not in event_ids
                or item.dataset_version != self.dataset_version
                or item.prompt_version not in versions
            ):
                continue
            key = (item.event_id, item.article_id)
            current = latest.get(key)
            if current is None or item.created_at > current.created_at:
                latest[key] = item
        return latest

    @staticmethod
    def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed

    @staticmethod
    def _system_prompt() -> str:
        return """You independently adjudicate a proposed correction to a
benchmark event using only exact passages already extracted from its cited
article. Approve only when every changed factual detail and date is supported,
the named entities match, and the revision preserves the identity of the
original event. Produce a concise revised title that states the approved claim
without adding facts. Use needs_human for ambiguity or incomplete evidence and reject
when the proposal changes to a different event or contradicts the passages.
Do not use outside knowledge. Return JSON only."""

    @staticmethod
    def _user_prompt(
        event: Event,
        article: Article,
        extraction: EventEvidenceExtraction,
        proposed_claim: str,
        proposed_date: Optional[str],
    ) -> str:
        payload = {
            "original_event": {
                "title": event.title,
                "description": event.description,
                "occurred_date": (
                    event.occurred_date.isoformat() if event.occurred_date else None
                ),
            },
            "proposed_revision": {
                "current_title_proposal": extraction.proposed_title,
                "description": proposed_claim,
                "occurred_date": proposed_date,
            },
            "article": {
                "title": article.title,
                "published_date": article.published_date.isoformat(),
            },
            "exact_evidence": {
                "supporting_passages": extraction.supporting_passages,
                "contradicting_passages": extraction.contradicting_passages,
                "date_passages": extraction.date_passages,
            },
            "response_schema": RevisionAdjudicationResponse.model_json_schema(),
        }
        return json.dumps(payload, ensure_ascii=True)
