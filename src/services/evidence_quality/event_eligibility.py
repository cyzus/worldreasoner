"""Plan and persist event-level metric eligibility for dataset freezing."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    ArticleQualityRecord,
    DatasetRepairRecord,
    DateLabel,
    EntityLabel,
    Event,
    EventEvidenceExtraction,
    EventEvidenceVerification,
    EventMetricEligibilityRecord,
    EventOutcomeImpact,
    MetricEligibilityStatus,
    RepairAction,
    ReviewStatus,
    SupportLabel,
)
from src.services.evidence_quality.event_grounding import (
    REVISION_ADJUDICATOR_VERSION,
    TERMINAL_VALIDATION_VERSION,
    TRACEABILITY_VERSION,
    VERIFIER_PROMPT_VERSION,
)
from src.services.evidence_quality.orphan_citation import (
    OrphanCitationRoute,
    OrphanCitationService,
)
from src.services.evidence_quality.service import EvidenceQualityService


EVENT_ELIGIBILITY_POLICY_VERSION = "event-eligibility-v1"
HUMAN_REVISION_ADJUDICATION_VERSION = "human-revision-adjudication-v1"
CURRENT_GROUNDING_PROMPT_VERSIONS = {
    VERIFIER_PROMPT_VERSION,
    TRACEABILITY_VERSION,
    TERMINAL_VALIDATION_VERSION,
    REVISION_ADJUDICATOR_VERSION,
    HUMAN_REVISION_ADJUDICATION_VERSION,
}


class EventEligibilityService:
    """Classify every non-outcome event under a versioned KER policy."""

    def __init__(self, db: GenericDatabase, dataset_version: str) -> None:
        self.db = db
        self.dataset_version = dataset_version
        self.quality = EvidenceQualityService(db, dataset_version)

    def plan(
        self,
        key_event_top_k: int = 5,
        key_event_min_score: float = 0.20,
        policy_version: str = EVENT_ELIGIBILITY_POLICY_VERSION,
    ) -> List[EventMetricEligibilityRecord]:
        """Return proposed records without changing the database."""
        events = self.db.get_many(Event)
        articles = {item.id: item for item in self.db.get_many(Article)}
        quality_records = self._latest_quality_records()
        verifications = self._latest_verifications()
        repairs = self._applied_repairs()
        orphan_routes = {
            str(item["event_id"]): str(item["route"])
            for item in OrphanCitationService(
                self.db, self.dataset_version
            ).classify()
        }
        resolved: Dict[str, Tuple[MetricEligibilityStatus, List[str], List[Any]]] = {}
        for event in events:
            if event.is_outcome:
                continue
            cited_ids = self._citation_ids(event)
            existing_ids = [item for item in cited_ids if item in articles]
            current = [
                verifications[(event.id, article_id)]
                for article_id in existing_ids
                if (event.id, article_id) in verifications
            ]
            eligible_article_ids = [
                article_id
                for article_id in existing_ids
                if article_id in quality_records
                and self.quality.article_is_eligible_for_llm(
                    quality_records[article_id]
                )
            ]
            status, reasons = self._classify_event(
                orphan_route=orphan_routes.get(event.id),
                cited_ids=cited_ids,
                existing_ids=existing_ids,
                eligible_article_ids=eligible_article_ids,
                decisions=current,
                has_applied_repair=bool(repairs.get(event.id)),
            )
            if (
                event.metadata.get("date_certainty")
                in {"coarse_period", "unclear"}
                and status
                in {
                    MetricEligibilityStatus.ELIGIBLE,
                    MetricEligibilityStatus.ELIGIBLE_REPAIRED,
                }
            ):
                status = MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE
                reasons = ["insufficient_event_date_precision"]
            event_repairs = sorted(
                repairs.get(event.id, []), key=lambda item: item.created_at
            )
            if event_repairs:
                terminal_status = event_repairs[-1].after.get("metric_status")
                if terminal_status:
                    status = MetricEligibilityStatus(str(terminal_status))
                    reasons = [
                        str(value)
                        for value in event_repairs[-1].after.get(
                            "reason_codes", ["terminal_source_recovery"]
                        )
                    ]
            if event.metadata.get("claim_promotion_pending_eligibility"):
                status = MetricEligibilityStatus.PENDING_REVISION
                reasons = ["claim_promoted_revalidate_eligibility"]
            accepted = [
                item
                for item in current
                if item.action == RepairAction.ACCEPT
                and item.article_id in eligible_article_ids
            ]
            resolved[event.id] = (status, reasons, accepted)

        # Ranked only now that every status is known. Key events are what a
        # human is asked to annotate, so an event whose sources did not survive
        # verification must not take one of the five slots away from an event
        # that did, however high it scores for impact.
        key_events = self._key_event_ranking(
            events,
            key_event_top_k=key_event_top_k,
            key_event_min_score=key_event_min_score,
            selectable_event_ids={
                event_id
                for event_id, (status, _reasons, _accepted) in resolved.items()
                if status
                in {
                    MetricEligibilityStatus.ELIGIBLE,
                    MetricEligibilityStatus.ELIGIBLE_REPAIRED,
                }
            },
        )

        records: List[EventMetricEligibilityRecord] = []
        for event in events:
            if event.is_outcome:
                continue
            status, reasons, accepted = resolved[event.id]
            key_score, key_rank = key_events.get(event.id, (None, None))
            records.append(
                EventMetricEligibilityRecord(
                    event_id=event.id,
                    question_id=event.extracted_for_question_id,
                    dataset_version=self.dataset_version,
                    status=status,
                    reason_codes=reasons,
                    evidence_article_ids=[item.article_id for item in accepted],
                    verification_ids=[item.id for item in accepted],
                    repair_record_ids=[item.id for item in repairs.get(event.id, [])],
                    is_key_event=key_rank is not None,
                    key_event_score=key_score,
                    key_event_rank=key_rank,
                    policy_version=policy_version,
                )
            )
        return records

    def apply(
        self, records: List[EventMetricEligibilityRecord]
    ) -> List[EventMetricEligibilityRecord]:
        """Append a complete eligibility-plan revision to the dataset."""
        self.db.create_table(EventMetricEligibilityRecord)
        with self.db.batch():
            for record in records:
                self.db.save(EventMetricEligibilityRecord, record)
        return records

    def finalize_pending(
        self,
        actor: str,
        include_key_events: bool = False,
        apply: bool = False,
        policy_version: str = EVENT_ELIGIBILITY_POLICY_VERSION,
    ) -> List[Dict[str, object]]:
        """Terminally exclude unresolved events at the dataset freeze boundary."""
        pending_statuses = {
            MetricEligibilityStatus.PENDING_REVISION,
            MetricEligibilityStatus.PENDING_SOURCE_RECOVERY,
        }
        targets = [
            record
            for record in self.plan(policy_version=policy_version)
            if (include_key_events or not record.is_key_event)
            and record.status in pending_statuses
        ]
        operations: List[Dict[str, object]] = []
        for record in targets:
            reason = (
                "pending_revision_excluded_at_freeze"
                if record.status == MetricEligibilityStatus.PENDING_REVISION
                else "pending_source_excluded_at_freeze"
            )
            operations.append(
                {
                    "event_id": record.event_id,
                    "question_id": record.question_id,
                    "before_status": record.status.value,
                    "metric_status": (
                        MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE.value
                    ),
                    "reason_code": reason,
                    "is_key_event": record.is_key_event,
                    "key_event_score": record.key_event_score,
                    "key_event_rank": record.key_event_rank,
                }
            )
        if not apply:
            return operations

        self.db.create_table(EventMetricEligibilityRecord)
        self.db.create_table(DatasetRepairRecord)
        with self.db.batch():
            for operation in operations:
                event_id = str(operation["event_id"])
                repair = DatasetRepairRecord(
                    dataset_version=self.dataset_version,
                    event_id=event_id,
                    action=RepairAction.DEFER_UNVERIFIABLE,
                    before={"metric_status": operation["before_status"]},
                    after={
                        "metric_status": operation["metric_status"],
                        "reason_codes": [operation["reason_code"]],
                    },
                    applied=True,
                    actor=actor,
                )
                self.db.save(DatasetRepairRecord, repair)
                self.db.save(
                    EventMetricEligibilityRecord,
                    EventMetricEligibilityRecord(
                        event_id=event_id,
                        question_id=operation["question_id"],
                        dataset_version=self.dataset_version,
                        status=MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE,
                        reason_codes=[str(operation["reason_code"])],
                        repair_record_ids=[repair.id],
                        is_key_event=bool(operation.get("is_key_event", False)),
                        key_event_score=operation.get("key_event_score"),
                        key_event_rank=operation.get("key_event_rank"),
                        policy_version=policy_version,
                        decided_by=actor,
                    ),
                )
        return operations

    def finalize_non_key_pending(
        self,
        actor: str,
        apply: bool = False,
        policy_version: str = EVENT_ELIGIBILITY_POLICY_VERSION,
    ) -> List[Dict[str, object]]:
        """Backward-compatible wrapper for non-key terminalization."""
        return self.finalize_pending(
            actor=actor,
            include_key_events=False,
            apply=apply,
            policy_version=policy_version,
        )

    @staticmethod
    def summarize(
        records: List[EventMetricEligibilityRecord],
    ) -> Dict[str, object]:
        """Summarize all-event and KER-priority eligibility states."""
        status_counts = Counter(item.status.value for item in records)
        key_records = [item for item in records if item.is_key_event]
        key_status_counts = Counter(item.status.value for item in key_records)
        unresolved_statuses = {
            MetricEligibilityStatus.PENDING_REVISION,
            MetricEligibilityStatus.PENDING_SOURCE_RECOVERY,
        }
        return {
            "events": len(records),
            "status_counts": dict(sorted(status_counts.items())),
            "key_events": len(key_records),
            "key_event_status_counts": dict(sorted(key_status_counts.items())),
            "unresolved_events": sum(
                item.status in unresolved_statuses for item in records
            ),
            "unresolved_key_events": sum(
                item.status in unresolved_statuses for item in key_records
            ),
        }

    def prioritized_orphan_queues(
        self,
        records: List[EventMetricEligibilityRecord],
    ) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
        """Return revision and recovery queues sorted by exact KER relevance."""
        eligibility = {item.event_id: item for item in records}
        revisions: List[Dict[str, object]] = []
        recoveries: List[Dict[str, object]] = []
        for item in OrphanCitationService(self.db, self.dataset_version).classify():
            record = eligibility[str(item["event_id"])]
            enriched = dict(item)
            enriched.update(
                {
                    "is_key_event": record.is_key_event,
                    "key_event_score": record.key_event_score,
                    "key_event_rank": record.key_event_rank,
                    "proposed_eligibility_status": record.status.value,
                    "eligibility_reason_codes": record.reason_codes,
                }
            )
            if item["route"] == OrphanCitationRoute.REVISION_ALTERNATIVE.value:
                revisions.append(enriched)
            elif item["route"] == OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value:
                recoveries.append(enriched)
        def sort_key(row: Dict[str, object]) -> Tuple[bool, int, float, str]:
            return (
                not bool(row["is_key_event"]),
                int(row["key_event_rank"] or 10**9),
                -float(row["key_event_score"] or 0.0),
                str(row["event_id"]),
            )

        return sorted(revisions, key=sort_key), sorted(recoveries, key=sort_key)

    def plan_revision_adjudication(
        self,
        decisions: List[Dict[str, str]],
        key_event_top_k: int = 5,
        key_event_min_score: float = 0.20,
        require_complete: bool = True,
    ) -> List[Dict[str, object]]:
        """Validate researcher decisions and return explicit mutation plans."""
        allowed = {
            "approve_revision",
            "reject_revision",
            "needs_source",
            "exclude_semantic_revision",
            "exclude_date_unverifiable",
        }
        allowed_date_certainty = {
            "exact",
            "approximate",
            "coarse_period",
            "unclear",
        }
        eligibility = {
            item.event_id: item
            for item in self.plan(
                key_event_top_k=key_event_top_k,
                key_event_min_score=key_event_min_score,
            )
        }
        revision_items = self._current_revision_items(eligibility)
        seen = set()
        operations: List[Dict[str, object]] = []
        for row in decisions:
            event_id = row.get("event_id", "").strip()
            decision = row.get("decision", "").strip()
            if not event_id or event_id in seen:
                raise ValueError(f"Missing or duplicate event_id: {event_id!r}")
            seen.add(event_id)
            if event_id not in revision_items:
                raise ValueError(
                    f"Event is not in the current revision queue: {event_id}"
                )
            if decision not in allowed:
                raise ValueError(f"Invalid decision for {event_id}: {decision!r}")
            event = self.db.get(Event, event_id)
            if event is None:
                raise ValueError(f"Unknown event: {event_id}")
            item = revision_items[event_id]
            revised_title = row.get("revised_title", "").strip() or str(
                item.get("proposed_title") or ""
            )
            revised_claim = row.get("revised_claim", "").strip() or item.get(
                "proposed_claim"
            )
            date_certainty = row.get("date_certainty", "").strip()
            if not date_certainty:
                verification = self.db.get(
                    EventEvidenceVerification, str(item["verification_id"])
                )
                if verification and verification.date_validity == DateLabel.CORRECT:
                    date_certainty = "exact"
                elif (
                    verification
                    and verification.date_validity == DateLabel.NEAR_MATCH
                ):
                    date_certainty = "approximate"
                elif item.get("proposed_date"):
                    date_certainty = "exact"
                else:
                    date_certainty = "unclear"
            if date_certainty not in allowed_date_certainty:
                raise ValueError(
                    f"Invalid date certainty for {event_id}: {date_certainty!r}"
                )
            revised_date_expression = row.get("revised_date", "").strip()
            revised_date = revised_date_expression
            if date_certainty in {"coarse_period", "unclear"}:
                revised_date = None
            elif not revised_date:
                revised_date = item.get("proposed_date")
            if (
                decision == "approve_revision"
                and date_certainty in {"exact", "approximate"}
                and not revised_date
            ):
                raise ValueError(
                    f"Approved {date_certainty} date requires a date: {event_id}"
                )
            if decision == "approve_revision" and date_certainty in {
                "exact",
                "approximate",
            }:
                try:
                    self._parse_datetime(revised_date)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid precise date for {event_id}: {revised_date!r}"
                    ) from exc
            if (
                decision == "approve_revision"
                and date_certainty == "coarse_period"
                and not revised_date_expression
            ):
                raise ValueError(
                    f"Coarse date requires a month or range: {event_id}"
                )
            if decision == "approve_revision" and not (
                revised_title or revised_claim or revised_date
            ):
                raise ValueError(
                    f"Approved revision has no revised fields: {event_id}"
                )
            if decision == "approve_revision" and not revised_title:
                raise ValueError(
                    f"Approved revision has no model-proposed title: {event_id}"
                )
            original_date = (
                event.occurred_date.isoformat() if event.occurred_date else None
            )
            if (
                decision == "approve_revision"
                and revised_title == event.title
                and (revised_claim or event.description) == event.description
                and revised_date == original_date
                and (
                    revised_date_expression
                    if date_certainty == "coarse_period"
                    else None
                )
                == event.metadata.get("occurred_date_expression")
            ):
                raise ValueError(
                    "Approved revision does not change title, claim, or date: "
                    f"{event_id}"
                )
            metric_record = eligibility[event_id]
            operations.append(
                {
                    "event_id": event_id,
                    "decision": decision,
                    "note": row.get("note", "").strip(),
                    "selected_article_id": item["selected_article_id"],
                    "verification_id": item["verification_id"],
                    "missing_article_ids": item["missing_article_ids"],
                    "before": {
                        "title": event.title,
                        "description": event.description,
                        "occurred_date": (
                            event.occurred_date.isoformat()
                            if event.occurred_date
                            else None
                        ),
                        "source_article_id": event.source_article_id,
                        "article_ids": list(event.article_ids),
                        "date_certainty": event.metadata.get("date_certainty"),
                        "occurred_date_expression": event.metadata.get(
                            "occurred_date_expression"
                        ),
                    },
                    "after": {
                        "title": revised_title or event.title,
                        "description": revised_claim or event.description,
                        "occurred_date": revised_date
                        or (
                            event.occurred_date.isoformat()
                            if event.occurred_date
                            else None
                        ),
                        "date_certainty": date_certainty,
                        "occurred_date_expression": (
                            revised_date_expression
                            if date_certainty == "coarse_period"
                            else None
                        ),
                    },
                    "is_key_event": metric_record.is_key_event,
                    "key_event_score": metric_record.key_event_score,
                    "key_event_rank": metric_record.key_event_rank,
                }
            )
        missing_decisions = sorted(set(revision_items) - seen)
        if require_complete and missing_decisions:
            raise ValueError(
                "Adjudication is incomplete; missing decisions for: "
                + ", ".join(missing_decisions)
            )
        return operations

    def apply_revision_adjudication(
        self,
        operations: List[Dict[str, object]],
        actor: str,
        policy_version: str = EVENT_ELIGIBILITY_POLICY_VERSION,
    ) -> Dict[str, List[Dict[str, object]]]:
        """Apply approved revisions/exclusions and return follow-up queues."""
        self.db.create_table(EventMetricEligibilityRecord)
        validation_pairs: List[Dict[str, object]] = []
        recovery_items: List[Dict[str, object]] = []
        applied: List[Dict[str, object]] = []
        with self.db.batch():
            for operation in operations:
                event_id = str(operation["event_id"])
                event = self.db.get(Event, event_id)
                if event is None:
                    raise ValueError(f"Unknown event: {event_id}")
                decision = str(operation["decision"])
                missing_ids = set(operation["missing_article_ids"])
                selected_article_id = str(operation["selected_article_id"])
                if decision in {"reject_revision", "needs_source"}:
                    routing = DatasetRepairRecord(
                        dataset_version=self.dataset_version,
                        event_id=event_id,
                        action=RepairAction.RELINK,
                        verification_id=str(operation["verification_id"]),
                        before=dict(operation["before"]),
                        after={
                            "route": "event_source_recovery",
                            "review_decision": decision,
                            "note": operation["note"],
                        },
                        applied=True,
                        actor=actor,
                    )
                    self.db.save(DatasetRepairRecord, routing)
                    applied.append(
                        {**operation, "repair_record_id": routing.id}
                    )
                    recovery_items.append(operation)
                    continue

                before = dict(operation["before"])
                event.article_ids = [
                    item for item in event.article_ids if item not in missing_ids
                ]
                if event.source_article_id in missing_ids:
                    event.source_article_id = None
                if decision == "approve_revision":
                    after = dict(operation["after"])
                    event.title = str(after["title"])
                    event.description = str(after["description"])
                    event.occurred_date = self._parse_datetime(after["occurred_date"])
                    event.metadata = {
                        **event.metadata,
                        "date_certainty": after["date_certainty"],
                    }
                    if after["occurred_date_expression"]:
                        event.metadata["occurred_date_expression"] = after[
                            "occurred_date_expression"
                        ]
                    else:
                        event.metadata.pop("occurred_date_expression", None)
                    if selected_article_id not in event.article_ids:
                        event.article_ids.append(selected_article_id)
                    if event.source_article_id is None:
                        event.source_article_id = selected_article_id
                    event.review_status = ReviewStatus.REVISED
                    event.review_note = str(operation["note"] or "") or None
                    repair_action = RepairAction.REVISE
                    prior_verification = self.db.get(
                        EventEvidenceVerification,
                        str(operation["verification_id"]),
                    )
                    if prior_verification is None:
                        raise ValueError(
                            "Approved revision is missing its verification: "
                            f"{event_id}"
                        )
                    accepted = EventEvidenceVerification(
                        extraction_id=prior_verification.extraction_id,
                        event_id=event_id,
                        article_id=selected_article_id,
                        dataset_version=self.dataset_version,
                        support=SupportLabel.FULL,
                        date_validity=(
                            DateLabel.CORRECT
                            if after["date_certainty"] == "exact"
                            else DateLabel.NEAR_MATCH
                        ),
                        entity_match=EntityLabel.CORRECT,
                        action=RepairAction.ACCEPT,
                        confidence=1.0,
                        reason_codes=["researcher_approved_revision"],
                        notes=str(operation["note"] or "") or None,
                        model="human_researcher",
                        prompt_version=HUMAN_REVISION_ADJUDICATION_VERSION,
                    )
                    self.db.save(EventEvidenceVerification, accepted)
                    operation["accepted_verification_id"] = accepted.id
                    validation_pairs.append(
                        {
                            "event_id": event_id,
                            "article_id": selected_article_id,
                            "pair_id": f"{event_id}::{selected_article_id}",
                        }
                    )
                else:
                    is_date_exclusion = decision == "exclude_date_unverifiable"
                    metric_status = (
                        MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE
                        if is_date_exclusion
                        else MetricEligibilityStatus.EXCLUDED_SEMANTIC_REVISION
                    )
                    reason_code = (
                        "human_insufficient_date_precision"
                        if is_date_exclusion
                        else "human_semantic_revision_exclusion"
                    )
                    after = {
                        "source_article_id": event.source_article_id,
                        "article_ids": list(event.article_ids),
                        "metric_status": metric_status.value,
                    }
                    event.review_status = ReviewStatus.REJECTED
                    event.review_note = str(operation["note"] or "") or None
                    repair_action = RepairAction.REJECT
                    self.db.save(
                        EventMetricEligibilityRecord,
                        EventMetricEligibilityRecord(
                            event_id=event_id,
                            question_id=event.extracted_for_question_id,
                            dataset_version=self.dataset_version,
                            status=metric_status,
                            reason_codes=[reason_code],
                            is_key_event=bool(operation["is_key_event"]),
                            key_event_score=operation["key_event_score"],
                            key_event_rank=operation["key_event_rank"],
                            policy_version=policy_version,
                            decided_by=actor,
                        ),
                    )
                event.updated_at = datetime.now(timezone.utc)
                self.db.save(Event, event)
                repair = DatasetRepairRecord(
                    dataset_version=self.dataset_version,
                    event_id=event_id,
                    action=repair_action,
                    verification_id=str(
                        operation.get("accepted_verification_id")
                        or operation["verification_id"]
                    ),
                    before=before,
                    after=after,
                    applied=True,
                    actor=actor,
                )
                self.db.save(DatasetRepairRecord, repair)
                applied.append({**operation, "repair_record_id": repair.id})
        return {
            "applied": applied,
            "validation_pairs": validation_pairs,
            "recovery_items": recovery_items,
        }

    def _current_revision_items(
        self,
        eligibility: Dict[str, EventMetricEligibilityRecord],
    ) -> Dict[str, Dict[str, object]]:
        """Build revision items from current eligibility, not legacy orphan routes."""
        target_ids = {
            event_id
            for event_id, record in eligibility.items()
            if record.status == MetricEligibilityStatus.PENDING_REVISION
        }
        latest = self._latest_verifications()
        extractions = {
            item.id: item for item in self.db.get_many(EventEvidenceExtraction)
        }
        events = {
            item.id: item
            for item in self.db.get_many(Event)
            if item.id in target_ids
        }
        article_ids = {item.id for item in self.db.get_many(Article)}
        candidates: Dict[str, List[EventEvidenceVerification]] = defaultdict(list)
        for (event_id, _), verification in latest.items():
            if event_id in target_ids and verification.action == RepairAction.REVISE:
                candidates[event_id].append(verification)

        items: Dict[str, Dict[str, object]] = {}
        for event_id in sorted(target_ids):
            revisions = candidates.get(event_id, [])
            selected = max(
                revisions,
                key=lambda item: (item.confidence, item.created_at),
                default=None,
            )
            if selected is None:
                continue
            extraction = extractions.get(selected.extraction_id)
            if extraction is None:
                continue
            event = events.get(event_id)
            if event is None:
                continue
            items[event_id] = {
                "event_id": event_id,
                "selected_article_id": selected.article_id,
                "verification_id": selected.id,
                "missing_article_ids": [
                    article_id
                    for article_id in self._citation_ids(event)
                    if article_id not in article_ids
                ],
                "proposed_title": extraction.proposed_title,
                "proposed_claim": extraction.proposed_claim,
                "proposed_date": extraction.proposed_date,
            }
        return items

    @staticmethod
    def _citation_ids(event: Event) -> List[str]:
        values = [event.source_article_id, *event.article_ids]
        return list(dict.fromkeys(item for item in values if item))

    @staticmethod
    def _parse_datetime(value: object) -> Optional[datetime]:
        if value in (None, ""):
            return None
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed

    @staticmethod
    def _classify_event(
        orphan_route: Optional[str],
        cited_ids: List[str],
        existing_ids: List[str],
        eligible_article_ids: List[str],
        decisions: List[EventEvidenceVerification],
        has_applied_repair: bool,
    ) -> Tuple[MetricEligibilityStatus, List[str]]:
        if orphan_route == OrphanCitationRoute.REVISION_ALTERNATIVE.value:
            return MetricEligibilityStatus.PENDING_REVISION, [
                "orphan_citation",
                "supported_revision_available",
            ]
        if orphan_route == OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value:
            return MetricEligibilityStatus.PENDING_SOURCE_RECOVERY, [
                "orphan_citation",
                "no_accepted_source",
            ]

        accepted = [
            item
            for item in decisions
            if item.action == RepairAction.ACCEPT
            and item.article_id in eligible_article_ids
        ]
        if accepted:
            status = (
                MetricEligibilityStatus.ELIGIBLE_REPAIRED
                if has_applied_repair
                else MetricEligibilityStatus.ELIGIBLE
            )
            reason = (
                "accepted_repaired_source"
                if has_applied_repair
                else "accepted_source"
            )
            return status, [reason]
        if any(item.action == RepairAction.REVISE for item in decisions):
            return MetricEligibilityStatus.PENDING_REVISION, [
                "supported_revision_available"
            ]
        if any(item.action == RepairAction.RELINK for item in decisions):
            return MetricEligibilityStatus.PENDING_SOURCE_RECOVERY, [
                "source_relink_required"
            ]
        if not cited_ids or not existing_ids:
            return MetricEligibilityStatus.EXCLUDED_MISSING_SOURCE, [
                "no_resolvable_source"
            ]
        if not eligible_article_ids:
            return MetricEligibilityStatus.EXCLUDED_INVALID_SOURCE, [
                "all_sources_blocked"
            ]
        if decisions and all(item.action == RepairAction.REJECT for item in decisions):
            return MetricEligibilityStatus.EXCLUDED_INVALID_SOURCE, [
                "all_sources_rejected"
            ]
        return MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE, [
            "no_accepted_support"
        ]

    def _latest_quality_records(self) -> Dict[str, ArticleQualityRecord]:
        latest: Dict[str, ArticleQualityRecord] = {}
        for item in self.db.get_many(ArticleQualityRecord):
            if item.dataset_version != self.dataset_version:
                continue
            current = latest.get(item.article_id)
            item_time = item.updated_at or item.created_at
            current_time = (
                (current.updated_at or current.created_at) if current else None
            )
            if current is None or item_time > current_time:
                latest[item.article_id] = item
        return latest

    def _latest_verifications(
        self,
    ) -> Dict[Tuple[str, str], EventEvidenceVerification]:
        latest: Dict[Tuple[str, str], EventEvidenceVerification] = {}
        for item in self.db.get_many(EventEvidenceVerification):
            if (
                item.dataset_version != self.dataset_version
                or item.prompt_version not in CURRENT_GROUNDING_PROMPT_VERSIONS
            ):
                continue
            key = (item.event_id, item.article_id)
            current = latest.get(key)
            if current is None or item.created_at > current.created_at:
                latest[key] = item
        return latest

    def _applied_repairs(self) -> Dict[str, List[DatasetRepairRecord]]:
        by_event: Dict[str, List[DatasetRepairRecord]] = defaultdict(list)
        for item in self.db.get_many(DatasetRepairRecord):
            if item.dataset_version == self.dataset_version and item.applied:
                by_event[item.event_id].append(item)
        return by_event

    def _key_event_ranking(
        self,
        events: List[Event],
        key_event_top_k: int,
        key_event_min_score: float,
        selectable_event_ids: Optional[Set[str]] = None,
    ) -> Dict[str, Tuple[float, int]]:
        scores: Dict[Tuple[str, str], float] = {}
        for item in self.db.get_many(EventOutcomeImpact):
            score = item.impact_magnitude * item.confidence
            key = (item.question_id, item.event_id)
            scores[key] = max(scores.get(key, 0.0), score)

        events_by_question: Dict[str, List[Event]] = defaultdict(list)
        for event in events:
            if event.extracted_for_question_id:
                events_by_question[event.extracted_for_question_id].append(event)

        ranking: Dict[str, Tuple[float, int]] = {}
        for question_id, question_events in events_by_question.items():
            ranked: List[Tuple[float, int, str]] = []
            for index, event in enumerate(question_events):
                if event.is_outcome:
                    continue
                score = scores.get((question_id, event.id), 0.0)
                if score >= key_event_min_score:
                    selectable = (
                        selectable_event_ids is None
                        or event.id in selectable_event_ids
                    )
                    ranked.append((selectable, score, index, event.id))
            # Sorted by usability first. Key events are both what a human is
            # asked to annotate and which broken events are worth repairing
            # first, so an event whose sources did not survive verification is
            # demoted rather than dropped: it may still hold a slot a question
            # cannot fill with verified evidence, but never one it can.
            ranked.sort(reverse=True)
            for rank, (_selectable, score, _index, event_id) in enumerate(
                ranked[:key_event_top_k], 1
            ):
                ranking[event_id] = (score, rank)
        return ranking
