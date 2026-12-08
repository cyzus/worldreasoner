"""Classify and safely repair event citations that reference missing articles."""

import asyncio
import hashlib
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol, Tuple
from urllib.parse import urlparse

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    DatasetRepairRecord,
    Event,
    EventEvidenceExtraction,
    EventEvidenceVerification,
    MetricEligibilityStatus,
    RepairAction,
)
from src.services.evidence_quality.event_grounding import (
    REVISION_ADJUDICATOR_VERSION,
    TERMINAL_VALIDATION_VERSION,
    TRACEABILITY_VERSION,
    VERIFIER_PROMPT_VERSION,
)
from src.services.evidence_quality.service import EvidenceQualityService
from src.tools.base.output_models import WebFetchOutput


class RecoverySearchProvider(Protocol):
    """Structured public search used to propose event-specific evidence."""

    def search_structured(
        self,
        query: str,
        categories: Optional[str] = None,
        language: Optional[str] = None,
        page: Optional[int] = 1,
    ) -> List[Dict[str, Any]]: ...


class RecoveryFetcher(Protocol):
    """Fetcher boundary used by orphan event-source recovery."""

    async def fetch_snapshot_async(
        self,
        url: str,
        timeout: int = 30,
        timestamp: Optional[str] = None,
    ) -> WebFetchOutput: ...


class OrphanCitationRoute(str, Enum):
    """Typed disposition for an event containing a missing article ID."""

    SAFE_ACCEPTED_ALTERNATIVE = "safe_accepted_alternative"
    REVISION_ALTERNATIVE = "revision_alternative"
    EVENT_SOURCE_RECOVERY = "event_source_recovery"


class OrphanCitationService:
    """Repair accepted alternatives and queue every non-automatic case."""

    def __init__(self, db: GenericDatabase, dataset_version: str) -> None:
        self.db = db
        self.dataset_version = dataset_version
        self.quality = EvidenceQualityService(db, dataset_version)
        for model in (
            Article,
            Event,
            EventEvidenceExtraction,
            EventEvidenceVerification,
            DatasetRepairRecord,
        ):
            self.db.create_table(model)

    async def discover_event_source(
        self,
        event: Event,
        searcher: RecoverySearchProvider,
        fetcher: RecoveryFetcher,
        timeout: int = 45,
        max_candidates: int = 5,
    ) -> Dict[str, object]:
        """Stage the first deterministic-gate-passing search result for an event."""
        queries = self._search_queries(event)
        attempts: List[Dict[str, object]] = []
        seen_urls = set()
        for query in queries:
            results = await asyncio.to_thread(
                searcher.search_structured,
                query,
                "news",
                "en",
                1,
            )
            for rank, result in enumerate(results[:max_candidates], 1):
                url = str(result.get("url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                matched_terms = self._salient_overlap(event, result)
                if not matched_terms:
                    attempts.append(
                        {
                            "query": query,
                            "rank": rank,
                            "url": url,
                            "search_title": result.get("title"),
                            "fetch_success": False,
                            "fetch_error": None,
                            "outcome": "search_result_event_mismatch",
                        }
                    )
                    continue
                output = await fetcher.fetch_snapshot_async(
                    url,
                    timeout=timeout,
                    timestamp=(
                        event.occurred_date.astimezone(timezone.utc).strftime(
                            "%Y%m%d%H%M%S"
                        )
                        if event.occurred_date
                        else None
                    ),
                )
                attempt = {
                    "query": query,
                    "rank": rank,
                    "url": url,
                    "search_title": result.get("title"),
                    "matched_terms": matched_terms,
                    "fetch_success": output.success,
                    "fetch_error": output.error,
                }
                if not output.success or len(output.content.strip()) < 100:
                    attempt["outcome"] = "fetch_failed"
                    attempts.append(attempt)
                    continue
                article = self._recovery_article(
                    event, result, output, query, rank
                )
                existing = self.db.get(Article, article.id)
                if existing is not None:
                    article = self._add_recovery_event(existing, event.id)
                self.db.save(Article, article)
                quality = self.quality.process_article(article)
                eligible = self.quality.article_is_eligible_for_cleanup(quality)
                attempt.update(
                    {
                        "article_id": article.id,
                        "outcome": (
                            "staged_for_cleanup"
                            if eligible
                            else "deterministic_gate_blocked"
                        ),
                        "quality_flags": [flag.value for flag in quality.flags],
                    }
                )
                attempts.append(attempt)
                if eligible:
                    return {
                        "event_id": event.id,
                        "queries": queries,
                        "matched_query": query,
                        "status": "candidate_staged",
                        "candidate_article_id": article.id,
                        "attempts": attempts,
                    }
        return {
            "event_id": event.id,
            "queries": queries,
            "status": "no_gate_passing_candidate",
            "candidate_article_id": None,
            "attempts": attempts,
        }

    def classify(self) -> List[Dict[str, object]]:
        """Return one deterministic route for every affected non-outcome event."""
        articles = {article.id for article in self.db.get_many(Article)}
        latest = self._latest_verifications()
        human_recovery_routes = {
            item.event_id
            for item in self.db.get_many(DatasetRepairRecord)
            if item.dataset_version == self.dataset_version
            and item.applied
            and item.action == RepairAction.RELINK
            and item.after.get("route") == "event_source_recovery"
        }
        extractions = {
            item.id: item for item in self.db.get_many(EventEvidenceExtraction)
        }
        rows: List[Dict[str, object]] = []
        for event in sorted(self.db.get_many(Event), key=lambda item: item.id):
            if event.is_outcome:
                continue
            cited_ids = self._citation_ids(event)
            missing_ids = [item for item in cited_ids if item not in articles]
            if not missing_ids:
                continue
            existing_ids = [item for item in cited_ids if item in articles]
            decisions = [
                latest[(event.id, article_id)]
                for article_id in existing_ids
                if (event.id, article_id) in latest
            ]
            accepted = [
                item for item in decisions if item.action == RepairAction.ACCEPT
            ]
            revisions = [
                item for item in decisions if item.action == RepairAction.REVISE
            ]
            if accepted:
                route = OrphanCitationRoute.SAFE_ACCEPTED_ALTERNATIVE
                selected = self._first_cited_decision(existing_ids, accepted)
            elif revisions and event.id not in human_recovery_routes:
                route = OrphanCitationRoute.REVISION_ALTERNATIVE
                selected = self._first_cited_decision(existing_ids, revisions)
            else:
                route = OrphanCitationRoute.EVENT_SOURCE_RECOVERY
                selected = None

            extraction = (
                extractions.get(selected.extraction_id) if selected else None
            )
            rows.append(
                {
                    "event_id": event.id,
                    "question_id": event.extracted_for_question_id,
                    "domain": (
                        event.domain.value
                        if hasattr(event.domain, "value")
                        else str(event.domain)
                    ),
                    "event_title": event.title,
                    "event_description": event.description,
                    "occurred_date": (
                        event.occurred_date.isoformat()
                        if event.occurred_date
                        else None
                    ),
                    "missing_article_ids": missing_ids,
                    "primary_citation_missing": event.source_article_id in missing_ids,
                    "existing_article_ids": existing_ids,
                    "existing_actions": {
                        item.article_id: item.action.value for item in decisions
                    },
                    "route": route.value,
                    "selected_article_id": (
                        selected.article_id if selected else None
                    ),
                    "verification_id": selected.id if selected else None,
                    "proposed_claim": (
                        extraction.proposed_claim if extraction else None
                    ),
                    "proposed_date": (
                        extraction.proposed_date if extraction else None
                    ),
                    "search_query": self._search_query(event),
                }
            )
        return rows

    def safe_repair_plan(self) -> List[Dict[str, object]]:
        """Build citation-only changes backed by accepted alternate evidence."""
        plan = []
        for item in self.classify():
            if item["route"] != OrphanCitationRoute.SAFE_ACCEPTED_ALTERNATIVE.value:
                continue
            event = self.db.get(Event, str(item["event_id"]))
            selected_id = item["selected_article_id"]
            if event is None or not isinstance(selected_id, str):
                continue
            missing = set(item["missing_article_ids"])
            after_source = (
                selected_id
                if event.source_article_id in missing
                else event.source_article_id
            )
            after_articles = [
                article_id
                for article_id in event.article_ids
                if article_id not in missing
            ]
            if after_source and after_source not in after_articles:
                after_articles.insert(0, after_source)
            plan.append(
                {
                    **item,
                    "before": {
                        "source_article_id": event.source_article_id,
                        "article_ids": event.article_ids,
                    },
                    "after": {
                        "source_article_id": after_source,
                        "article_ids": list(dict.fromkeys(after_articles)),
                    },
                }
            )
        return plan

    def apply_safe_repairs(self) -> List[Dict[str, object]]:
        """Apply accepted-alternative citation repairs with append-only lineage."""
        applied = []
        for update in self.safe_repair_plan():
            event = self.db.get(Event, str(update["event_id"]))
            if event is None:
                continue
            before = dict(update["before"])
            after = dict(update["after"])
            lineage_item = {
                "missing_article_ids": list(update["missing_article_ids"]),
                "selected_article_id": update["selected_article_id"],
                "verification_id": update["verification_id"],
                "route": update["route"],
            }
            metadata = dict(event.metadata)
            lineage = list(metadata.get("orphan_citation_repairs", []))
            if lineage_item not in lineage:
                lineage.append(lineage_item)
            metadata["orphan_citation_repairs"] = lineage
            event.source_article_id = after["source_article_id"]
            event.article_ids = after["article_ids"]
            event.metadata = metadata
            event.updated_at = datetime.now(timezone.utc)
            ledger = DatasetRepairRecord(
                dataset_version=self.dataset_version,
                event_id=event.id,
                action=RepairAction.RELINK,
                verification_id=str(update["verification_id"]),
                before={**before, **lineage_item},
                after=after,
                applied=True,
                actor="automated_orphan_citation_repair",
            )
            with self.db.batch():
                self.db.save(Event, event)
                self.db.save(DatasetRepairRecord, ledger)
            applied.append({**update, "dataset_repair_record_id": ledger.id})
        return applied

    def grounded_recovery_plan(self) -> List[Dict[str, object]]:
        """Plan relinks for event-scoped candidates with an accept decision."""
        articles = {article.id: article for article in self.db.get_many(Article)}
        latest = self._latest_verifications()
        plan = []
        for article in articles.values():
            event_ids = article.metadata.get("orphan_recovery_for_event_ids", [])
            if not isinstance(event_ids, list):
                continue
            for event_id in event_ids:
                verification = latest.get((str(event_id), article.id))
                if verification is None or verification.action != RepairAction.ACCEPT:
                    continue
                event = self.db.get(Event, str(event_id))
                if event is None or event.is_outcome:
                    continue
                cited_ids = self._citation_ids(event)
                missing_ids = [item for item in cited_ids if item not in articles]
                if not missing_ids:
                    continue
                after_source = (
                    article.id
                    if event.source_article_id in missing_ids
                    else event.source_article_id
                )
                after_articles = [
                    article.id if item in missing_ids else item
                    for item in event.article_ids
                ]
                if after_source and after_source not in after_articles:
                    after_articles.insert(0, after_source)
                plan.append(
                    {
                        "event_id": event.id,
                        "candidate_article_id": article.id,
                        "verification_id": verification.id,
                        "missing_article_ids": missing_ids,
                        "before": {
                            "source_article_id": event.source_article_id,
                            "article_ids": event.article_ids,
                        },
                        "after": {
                            "source_article_id": after_source,
                            "article_ids": list(dict.fromkeys(after_articles)),
                        },
                    }
                )
        return sorted(plan, key=lambda item: str(item["event_id"]))

    def apply_grounded_recoveries(self) -> List[Dict[str, object]]:
        """Relink accepted recovery candidates and preserve before/after state."""
        applied = []
        for update in self.grounded_recovery_plan():
            event = self.db.get(Event, str(update["event_id"]))
            if event is None:
                continue
            before = dict(update["before"])
            after = dict(update["after"])
            lineage_item = {
                "missing_article_ids": list(update["missing_article_ids"]),
                "replacement_article_id": update["candidate_article_id"],
                "verification_id": update["verification_id"],
            }
            metadata = dict(event.metadata)
            lineage = list(metadata.get("orphan_source_recoveries", []))
            if lineage_item not in lineage:
                lineage.append(lineage_item)
            metadata["orphan_source_recoveries"] = lineage
            source = after["source_article_id"]
            event.source_article_id = str(source) if source else None
            event.article_ids = [str(item) for item in after["article_ids"]]
            event.metadata = metadata
            event.updated_at = datetime.now(timezone.utc)
            ledger = DatasetRepairRecord(
                dataset_version=self.dataset_version,
                event_id=event.id,
                action=RepairAction.RELINK,
                verification_id=str(update["verification_id"]),
                before={**before, **lineage_item},
                after=after,
                applied=True,
                actor="automated_orphan_source_recovery",
            )
            with self.db.batch():
                self.db.save(Event, event)
                self.db.save(DatasetRepairRecord, ledger)
            applied.append({**update, "dataset_repair_record_id": ledger.id})
        return applied

    def terminal_recovery_plan(
        self, reason_code: str
    ) -> List[Dict[str, object]]:
        """Plan conservative citation cleanup after bounded recovery is exhausted."""
        articles = {article.id for article in self.db.get_many(Article)}
        latest = self._latest_verifications()
        plan: List[Dict[str, object]] = []
        for item in self.classify():
            if item["route"] != OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value:
                continue
            event = self.db.get(Event, str(item["event_id"]))
            if event is None:
                continue
            missing_ids = set(str(value) for value in item["missing_article_ids"])
            existing_ids = [
                article_id
                for article_id in self._citation_ids(event)
                if article_id in articles
            ]
            eligible_ids = [
                article_id
                for article_id in existing_ids
                if (
                    (quality_record := self.quality.get_article_record(article_id))
                    is not None
                )
                and self.quality.article_is_eligible_for_llm(quality_record)
            ]
            decisions = [
                latest[(event.id, article_id)]
                for article_id in existing_ids
                if (event.id, article_id) in latest
            ]
            if not existing_ids:
                status = MetricEligibilityStatus.EXCLUDED_MISSING_SOURCE
            elif not eligible_ids or (
                decisions
                and all(
                    decision.action == RepairAction.REJECT
                    for decision in decisions
                )
            ):
                status = MetricEligibilityStatus.EXCLUDED_INVALID_SOURCE
            else:
                status = MetricEligibilityStatus.EXCLUDED_UNVERIFIABLE
            after_source = (
                event.source_article_id
                if event.source_article_id in articles
                else None
            )
            after_articles = [
                article_id
                for article_id in event.article_ids
                if article_id not in missing_ids and article_id in articles
            ]
            plan.append(
                {
                    "event_id": event.id,
                    "missing_article_ids": sorted(missing_ids),
                    "before": {
                        "source_article_id": event.source_article_id,
                        "article_ids": list(event.article_ids),
                    },
                    "after": {
                        "source_article_id": after_source,
                        "article_ids": list(dict.fromkeys(after_articles)),
                        "metric_status": status.value,
                        "reason_codes": [reason_code],
                    },
                }
            )
        return sorted(plan, key=lambda item: str(item["event_id"]))

    def apply_terminal_recoveries(
        self, reason_code: str, actor: str
    ) -> List[Dict[str, object]]:
        """Remove unresolved dangling IDs and persist terminal metric routing."""
        applied: List[Dict[str, object]] = []
        for update in self.terminal_recovery_plan(reason_code):
            event = self.db.get(Event, str(update["event_id"]))
            if event is None:
                continue
            before = dict(update["before"])
            after = dict(update["after"])
            event.source_article_id = after["source_article_id"]
            event.article_ids = [str(item) for item in after["article_ids"]]
            metadata = dict(event.metadata)
            terminal = list(metadata.get("orphan_source_terminal_resolutions", []))
            lineage_item = {
                "missing_article_ids": list(update["missing_article_ids"]),
                "metric_status": after["metric_status"],
                "reason_codes": list(after["reason_codes"]),
            }
            if lineage_item not in terminal:
                terminal.append(lineage_item)
            metadata["orphan_source_terminal_resolutions"] = terminal
            event.metadata = metadata
            event.updated_at = datetime.now(timezone.utc)
            repair = DatasetRepairRecord(
                dataset_version=self.dataset_version,
                event_id=event.id,
                action=RepairAction.RELINK,
                before={**before, **lineage_item},
                after=after,
                applied=True,
                actor=actor,
            )
            with self.db.batch():
                self.db.save(Event, event)
                self.db.save(DatasetRepairRecord, repair)
            applied.append({**update, "dataset_repair_record_id": repair.id})
        return applied

    def _latest_verifications(
        self,
    ) -> Dict[Tuple[str, str], EventEvidenceVerification]:
        versions = {
            VERIFIER_PROMPT_VERSION,
            TRACEABILITY_VERSION,
            TERMINAL_VALIDATION_VERSION,
            REVISION_ADJUDICATOR_VERSION,
        }
        latest: Dict[Tuple[str, str], EventEvidenceVerification] = {}
        for item in self.db.get_many(EventEvidenceVerification):
            if (
                item.dataset_version != self.dataset_version
                or item.prompt_version not in versions
            ):
                continue
            key = (item.event_id, item.article_id)
            current = latest.get(key)
            if current is None or item.created_at > current.created_at:
                latest[key] = item
        return latest

    @staticmethod
    def _citation_ids(event: Event) -> List[str]:
        return list(
            dict.fromkeys(
                item
                for item in [event.source_article_id, *event.article_ids]
                if item
            )
        )

    @staticmethod
    def _first_cited_decision(
        cited_ids: List[str],
        decisions: List[EventEvidenceVerification],
    ) -> EventEvidenceVerification:
        by_article = {item.article_id: item for item in decisions}
        return next(by_article[item] for item in cited_ids if item in by_article)

    @staticmethod
    def _search_query(event: Event) -> str:
        date = event.occurred_date.date().isoformat() if event.occurred_date else ""
        return f'"{event.title}" {date}'.strip()

    @staticmethod
    def _search_queries(event: Event) -> List[str]:
        year = str(event.occurred_date.year) if event.occurred_date else ""
        description = " ".join(event.description.split())[:220]
        return list(
            dict.fromkeys(
                query.strip()
                for query in (
                    OrphanCitationService._search_query(event),
                    f"{event.title} {year}",
                    f"{description} {year}",
                )
                if query.strip()
            )
        )

    @staticmethod
    def _recovery_article(
        event: Event,
        result: Dict[str, Any],
        output: WebFetchOutput,
        query: str,
        rank: int,
    ) -> Article:
        url = output.url or str(result.get("url") or "")
        article_id = "art_orphan_recovery_" + hashlib.sha256(
            url.encode("utf-8")
        ).hexdigest()[:20]
        title = str(output.title or result.get("title") or event.title).strip()
        if len(title) < 10:
            title = event.title
        published_date, observed = OrphanCitationService._published_date(
            result.get("publishedDate"),
            event.occurred_date,
        )
        hostname = urlparse(url).hostname or "recovered-source"
        return Article(
            id=article_id,
            title=title[:500],
            content=output.content,
            url=url,
            source=hostname,
            published_date=published_date,
            domain=event.domain,
            tags=list(event.tags),
            event_ids=[event.id],
            collected_for_question_id=event.extracted_for_question_id,
            metadata={
                "orphan_recovery_for_event_ids": [event.id],
                "orphan_recovery_query": query,
                "orphan_recovery_search_rank": rank,
                "published_date_observed": observed,
                "search_result_published_date": result.get("publishedDate"),
                "fetch_metadata": output.metadata,
            },
        )

    @staticmethod
    def _published_date(
        value: Any,
        fallback: Optional[datetime],
    ) -> Tuple[datetime, bool]:
        if isinstance(value, str) and value.strip():
            candidate = value.strip().replace("Z", "+00:00")
            try:
                parsed = datetime.fromisoformat(candidate)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed, True
            except ValueError:
                pass
        return fallback or datetime.now(timezone.utc), False

    @staticmethod
    def _add_recovery_event(article: Article, event_id: str) -> Article:
        metadata = dict(article.metadata)
        event_ids = list(metadata.get("orphan_recovery_for_event_ids", []))
        if event_id not in event_ids:
            event_ids.append(event_id)
        metadata["orphan_recovery_for_event_ids"] = event_ids
        article.metadata = metadata
        if event_id not in article.event_ids:
            article.event_ids.append(event_id)
        return article

    @staticmethod
    def _salient_overlap(
        event: Event,
        result: Dict[str, Any],
    ) -> List[str]:
        stopwords = {
            "about",
            "after",
            "against",
            "before",
            "could",
            "event",
            "from",
            "industry",
            "into",
            "over",
            "report",
            "settles",
            "state",
            "their",
            "there",
            "these",
            "this",
            "through",
            "under",
            "with",
            "would",
        }

        def tokens(value: str) -> set[str]:
            return {
                token.lower()
                for token in re.findall(r"[A-Za-z][A-Za-z0-9'-]+", value)
                if len(token) >= 5 and token.lower() not in stopwords
            }

        event_terms = tokens(f"{event.title} {event.description}")
        result_terms = tokens(
            f"{result.get('title') or ''} {result.get('content') or ''}"
        )
        return sorted(event_terms & result_terms)
