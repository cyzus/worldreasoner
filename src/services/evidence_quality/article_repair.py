"""Versioned repair of article snapshots without changing event citations."""

import asyncio
import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Protocol, Tuple

from src.core.database import GenericDatabase
from src.domain.models import (
    Article,
    ArticleQualityFlag,
    ArticleQualityRecord,
    ArticleRepairAction,
    ArticleRepairRecord,
    DatasetRepairRecord,
    Event,
    EventEvidenceVerification,
    QualityStatus,
    RepairAction,
)
from src.services.evidence_quality.event_grounding import (
    TERMINAL_VALIDATION_VERSION,
    TRACEABILITY_VERSION,
    VERIFIER_PROMPT_VERSION,
)
from src.services.evidence_quality.service import EvidenceQualityService
from src.tools.base.output_models import WebFetchOutput


class ArticleSnapshotFetcher(Protocol):
    """Network boundary used by article repair."""

    async def fetch_snapshot_async(
        self,
        url: str,
        timeout: int = 30,
        timestamp: Optional[str] = None,
    ) -> WebFetchOutput: ...


class ArticleSearchProvider(Protocol):
    """Structured web-search boundary used by source discovery."""

    def search_structured(
        self,
        query: str,
        categories: Optional[str] = None,
        language: Optional[str] = None,
        page: Optional[int] = 1,
    ) -> List[Dict[str, Any]]: ...


class ArticleRepairMappingService:
    """Apply cleanup-approved source replacements to v2 event citations."""

    def __init__(self, db: GenericDatabase, dataset_version: str) -> None:
        self.db = db
        self.dataset_version = dataset_version
        self.db.create_table(DatasetRepairRecord)

    def approved_mappings(self) -> Dict[str, ArticleRepairRecord]:
        """Return latest source mappings backed by cleanup-approved articles."""
        quality_records = {
            record.article_id: record
            for record in self.db.get_many(ArticleQualityRecord)
            if record.dataset_version == self.dataset_version
        }
        mappings = {}
        for source_id, repair in self._latest_repairs().items():
            replacement_id = repair.replacement_article_id
            quality = quality_records.get(replacement_id) if replacement_id else None
            if (
                repair.status == QualityStatus.COMPLETE
                and replacement_id
                and self.db.get(Article, replacement_id) is not None
                and quality is not None
                and quality.status == QualityStatus.COMPLETE
                and quality.cleaner_model
                and quality.clean_markdown
            ):
                mappings[source_id] = repair
        return mappings

    def plan(self) -> List[Dict[str, object]]:
        """Describe citation changes without mutating the dataset."""
        mappings = self.approved_mappings()
        plan = []
        for event in sorted(self.db.get_many(Event), key=lambda item: item.id):
            cited_ids = {
                article_id
                for article_id in [event.source_article_id, *event.article_ids]
                if article_id
            }
            applicable = {
                source_id: mappings[source_id]
                for source_id in sorted(cited_ids & mappings.keys())
            }
            if not applicable:
                continue
            replacements = {
                source_id: repair.replacement_article_id
                for source_id, repair in applicable.items()
                if repair.replacement_article_id
            }
            after_source = replacements.get(
                event.source_article_id,
                event.source_article_id,
            )
            after_articles = list(
                dict.fromkeys(
                    replacements.get(article_id, article_id)
                    for article_id in event.article_ids
                )
            )
            plan.append(
                {
                    "event_id": event.id,
                    "mappings": [
                        {
                            "source_article_id": source_id,
                            "replacement_article_id": replacements[source_id],
                            "article_repair_record_id": applicable[source_id].id,
                        }
                        for source_id in applicable
                    ],
                    "before": {
                        "source_article_id": event.source_article_id,
                        "article_ids": event.article_ids,
                    },
                    "after": {
                        "source_article_id": after_source,
                        "article_ids": after_articles,
                    },
                }
            )
        return plan

    def apply(self) -> List[Dict[str, object]]:
        """Apply planned mappings and persist before/after lineage."""
        applied = []
        for update in self.plan():
            event = self.db.get(Event, str(update["event_id"]))
            if event is None:
                continue
            before = dict(update["before"])
            after = dict(update["after"])
            mappings = list(update["mappings"])
            metadata = dict(event.metadata)
            lineage = list(metadata.get("article_source_replacements", []))
            existing = {
                (
                    item.get("source_article_id"),
                    item.get("replacement_article_id"),
                )
                for item in lineage
                if isinstance(item, dict)
            }
            for mapping in mappings:
                key = (
                    mapping["source_article_id"],
                    mapping["replacement_article_id"],
                )
                if key not in existing:
                    lineage.append(mapping)
                    existing.add(key)
            metadata["article_source_replacements"] = lineage
            event.source_article_id = after["source_article_id"]
            event.article_ids = after["article_ids"]
            event.metadata = metadata
            event.updated_at = datetime.now(timezone.utc)
            self.db.save(Event, event)

            ledger = DatasetRepairRecord(
                dataset_version=self.dataset_version,
                event_id=event.id,
                action=RepairAction.RELINK,
                before={**before, "mappings": mappings},
                after=after,
                applied=True,
                actor="automated_article_repair_mapping",
            )
            self.db.save(DatasetRepairRecord, ledger)
            applied.append({**update, "dataset_repair_record_id": ledger.id})
        return applied

    def _latest_repairs(self) -> Dict[str, ArticleRepairRecord]:
        latest = {}
        for record in self.db.get_many(ArticleRepairRecord):
            if record.dataset_version != self.dataset_version:
                continue
            current = latest.get(record.source_article_id)
            if current is None or record.created_at > current.created_at:
                latest[record.source_article_id] = record
        return latest


class ArticleRepairService:
    """Stage replacement snapshots while preserving original article rows."""

    def __init__(
        self,
        db: GenericDatabase,
        dataset_version: str,
        fetcher: ArticleSnapshotFetcher,
    ) -> None:
        self.db = db
        self.dataset_version = dataset_version
        self.fetcher = fetcher
        self.quality = EvidenceQualityService(db, dataset_version)
        self.db.create_table(ArticleRepairRecord)

    def blocked_event_articles(self) -> List[Tuple[Article, ArticleQualityRecord, int]]:
        """Return articles blocking every source of at least one cited event."""
        articles = {article.id: article for article in self.db.get_many(Article)}
        records = {
            record.article_id: record
            for record in self.db.get_many(ArticleQualityRecord)
            if record.dataset_version == self.dataset_version
        }
        current_versions = {
            VERIFIER_PROMPT_VERSION,
            TRACEABILITY_VERSION,
            TERMINAL_VALIDATION_VERSION,
        }
        decided_pairs = {
            (item.event_id, item.article_id)
            for item in self.db.get_many(EventEvidenceVerification)
            if item.dataset_version == self.dataset_version
            and item.prompt_version in current_versions
        }
        reference_counts: Counter[str] = Counter()
        for event in self.db.get_many(Event):
            if event.is_outcome:
                continue
            article_ids = list(
                dict.fromkeys(
                    value
                    for value in [event.source_article_id, *event.article_ids]
                    if value in articles and value in records
                )
            )
            if not article_ids:
                continue
            if any(
                (event.id, article_id) in decided_pairs
                for article_id in article_ids
            ):
                continue
            if all(
                not self.quality.article_is_eligible_for_llm(records[article_id])
                for article_id in article_ids
            ):
                reference_counts.update(article_ids)

        rows = []
        for article_id, reference_count in reference_counts.items():
            article = articles.get(article_id)
            if article is None:
                continue
            record = records.get(article_id)
            if record is None:
                record = self.quality.process_article(article)
            if self.quality.article_is_eligible_for_llm(record):
                continue
            rows.append((article, record, reference_count))
        rows.sort(key=lambda item: (-item[2], item[0].id))
        return rows

    def current_completed_sources(self) -> set[str]:
        """Return source IDs with a completed repair decision."""
        latest = self._latest_attempts()
        completed = set()
        for source_id, record in latest.items():
            if record.status != QualityStatus.COMPLETE:
                continue
            replacement = (
                self.db.get(Article, record.replacement_article_id)
                if record.replacement_article_id
                else None
            )
            if replacement is None:
                continue
            replacement_quality = self.quality.get_article_record(replacement.id)
            if replacement_quality and self.quality.article_is_eligible_for_cleanup(
                replacement_quality
            ):
                completed.add(source_id)
        return completed

    def current_staged_sources(self) -> set[str]:
        """Return sources whose recrawl produced a candidate for later routing."""
        return {
            source_id
            for source_id, record in self._latest_attempts().items()
            if record.status in {QualityStatus.COMPLETE, QualityStatus.NEEDS_REPAIR}
        }

    def source_attempt_counts(self) -> Counter[str]:
        """Return persisted attempt counts for bounded retries."""
        return Counter(
            record.source_article_id
            for record in self.db.get_many(ArticleRepairRecord)
            if record.dataset_version == self.dataset_version
        )

    def source_discovery_attempted_sources(self) -> set[str]:
        """Return sources with a completed bounded discovery decision."""
        return {
            record.source_article_id
            for record in self.db.get_many(ArticleRepairRecord)
            if record.dataset_version == self.dataset_version
            and (
                record.action == ArticleRepairAction.SOURCE_DISCOVERY
                or "source_discovery" in " ".join(record.reason_codes)
            )
        }

    def _latest_attempts(self) -> Dict[str, ArticleRepairRecord]:
        latest: Dict[str, ArticleRepairRecord] = {}
        for record in self.db.get_many(ArticleRepairRecord):
            if record.dataset_version != self.dataset_version:
                continue
            current = latest.get(record.source_article_id)
            if current is None or record.created_at > current.created_at:
                latest[record.source_article_id] = record
        return latest

    async def repair(
        self,
        article: Article,
        record: ArticleQualityRecord,
        timeout: int,
    ) -> ArticleRepairRecord:
        """Propose a canonical replacement or recrawl candidate."""
        canonical = self._eligible_duplicate(record)
        if canonical is not None:
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.CANONICAL_RELINK,
                status=QualityStatus.COMPLETE,
                replacement=canonical,
                reason_codes=["eligible_exact_duplicate"],
                metadata={"quality_flags": [flag.value for flag in record.flags]},
            )

        if not article.url:
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.DEFER_UNVERIFIABLE,
                status=QualityStatus.FAILED,
                reason_codes=["missing_source_url"],
            )

        fetch_url = self._repair_url(article.url)
        timestamp = article.published_date.astimezone(timezone.utc).strftime(
            "%Y%m%d%H%M%S"
        )
        output = await self.fetcher.fetch_snapshot_async(
            fetch_url,
            timeout=timeout,
            timestamp=timestamp,
        )
        if not output.success or len(output.content.strip()) < 100:
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.DEFER_UNVERIFIABLE,
                status=QualityStatus.FAILED,
                fetched_url=output.url,
                reason_codes=["recrawl_failed"],
                metadata={
                    "error": output.error or "empty_or_short_content",
                    "requested_url": fetch_url,
                },
            )

        replacement = self._replacement_article(article, output)
        self.db.save(Article, replacement)
        replacement_record = self.quality.process_article(replacement)
        canonical_replacement = self._eligible_duplicate(replacement_record)
        if canonical_replacement is not None:
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.CANONICAL_RELINK,
                status=QualityStatus.COMPLETE,
                replacement=canonical_replacement,
                fetched_url=output.url,
                reason_codes=["recrawl_matched_eligible_canonical_snapshot"],
                metadata={
                    "discarded_candidate_article_id": replacement.id,
                    "fetch_metadata": output.metadata,
                    "requested_url": fetch_url,
                    "original_quality_flags": [flag.value for flag in record.flags],
                    "replacement_quality_flags": [
                        flag.value for flag in replacement_record.flags
                    ],
                },
            )
        eligible = self.quality.article_is_eligible_for_cleanup(replacement_record)
        archived = bool(output.metadata.get("is_archived"))
        return self._save_attempt(
            article=article,
            action=(
                ArticleRepairAction.ARCHIVE_RECOVERY
                if archived
                else ArticleRepairAction.RECRAWL
            ),
            status=QualityStatus.COMPLETE if eligible else QualityStatus.NEEDS_REPAIR,
            replacement=replacement,
            fetched_url=output.url,
            reason_codes=(
                ["replacement_passed_deterministic_gate"]
                if eligible
                else ["replacement_failed_deterministic_gate"]
            ),
            metadata={
                "fetch_metadata": output.metadata,
                "requested_url": fetch_url,
                "original_quality_flags": [flag.value for flag in record.flags],
                "replacement_quality_flags": [
                    flag.value for flag in replacement_record.flags
                ],
            },
        )

    async def discover_replacement(
        self,
        article: Article,
        searcher: ArticleSearchProvider,
        timeout: int,
        max_candidates: int = 3,
        minimum_title_similarity: float = 0.86,
    ) -> ArticleRepairRecord:
        """Search for a high-confidence alternate snapshot of one article."""
        query_title = article.title.replace('"', " ").strip()
        if len(query_title) < 10:
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.DEFER_UNVERIFIABLE,
                status=QualityStatus.FAILED,
                reason_codes=["source_discovery_title_too_short"],
            )
        results = await asyncio.to_thread(
            searcher.search_structured,
            f'"{query_title}"',
            "news",
            article.language,
            1,
        )
        ranked = []
        for result in results:
            candidate_url = str(result.get("url") or "").strip()
            candidate_title = str(result.get("title") or "").strip()
            if not candidate_url or not candidate_title:
                continue
            similarity = self._title_similarity(article.title, candidate_title)
            if similarity >= minimum_title_similarity:
                ranked.append((similarity, candidate_title, candidate_url, result))
        ranked.sort(key=lambda item: (-item[0], item[2]))

        outcomes = []
        for similarity, candidate_title, candidate_url, result in ranked[
            :max_candidates
        ]:
            output = await self.fetcher.fetch_snapshot_async(
                candidate_url,
                timeout=timeout,
                timestamp=None,
            )
            outcome = {
                "url": candidate_url,
                "title": candidate_title,
                "title_similarity": round(similarity, 4),
                "published_date": result.get("publishedDate"),
                "fetch_success": output.success,
                "fetch_error": output.error,
            }
            outcomes.append(outcome)
            if not output.success or len(output.content.strip()) < 100:
                continue
            fetch_metadata = {
                **output.metadata,
                "source_discovery": {
                    "query": query_title,
                    "result_title": candidate_title,
                    "title_similarity": round(similarity, 4),
                    "published_date": result.get("publishedDate"),
                },
            }
            output = output.model_copy(
                update={
                    "title": output.title or candidate_title,
                    "metadata": fetch_metadata,
                }
            )
            replacement = self._replacement_article(article, output)
            self.db.save(Article, replacement)
            quality = self.quality.process_article(replacement)
            outcome["replacement_article_id"] = replacement.id
            outcome["quality_flags"] = [flag.value for flag in quality.flags]
            if not self.quality.article_is_eligible_for_cleanup(quality):
                continue
            return self._save_attempt(
                article=article,
                action=ArticleRepairAction.SOURCE_DISCOVERY,
                status=QualityStatus.COMPLETE,
                replacement=replacement,
                fetched_url=output.url,
                reason_codes=["discovered_replacement_passed_deterministic_gate"],
                metadata={
                    "query": query_title,
                    "candidate_outcomes": outcomes,
                },
            )

        return self._save_attempt(
            article=article,
            action=ArticleRepairAction.DEFER_UNVERIFIABLE,
            status=QualityStatus.FAILED,
            reason_codes=["source_discovery_no_eligible_replacement"],
            metadata={
                "query": query_title,
                "search_result_count": len(results),
                "title_matched_result_count": len(ranked),
                "candidate_outcomes": outcomes,
            },
        )

    @staticmethod
    def _title_similarity(left: str, right: str) -> float:
        """Compare titles after removing punctuation and repeated whitespace."""
        normalize = lambda value: " ".join(  # noqa: E731
            re.sub(r"[^a-z0-9]+", " ", value.lower()).split()
        )
        normalized_left = normalize(left)
        normalized_right = normalize(right)
        if not normalized_left or not normalized_right:
            return 0.0
        if normalized_left in normalized_right or normalized_right in normalized_left:
            return min(len(normalized_left), len(normalized_right)) / max(
                len(normalized_left), len(normalized_right)
            )
        return SequenceMatcher(None, normalized_left, normalized_right).ratio()

    @staticmethod
    def _repair_url(url: str) -> str:
        """Correct only unambiguous duplicated URL schemes."""
        if url.startswith("httpshttps://"):
            return "https://" + url.removeprefix("httpshttps://")
        if url.startswith("httphttp://"):
            return "http://" + url.removeprefix("httphttp://")
        return url

    def _eligible_duplicate(
        self,
        record: ArticleQualityRecord,
    ) -> Optional[Article]:
        if ArticleQualityFlag.EXACT_DUPLICATE not in record.flags:
            return None
        duplicate_id = record.metadata.get("duplicate_of_article_id")
        if not duplicate_id or duplicate_id == record.article_id:
            return None
        article = self.db.get(Article, duplicate_id)
        if article is None:
            return None
        duplicate_record = self.quality.ensure_article_record(article)
        if not self.quality.article_is_eligible_for_llm(duplicate_record):
            return None
        return article

    def _replacement_article(
        self,
        original: Article,
        output: WebFetchOutput,
    ) -> Article:
        content_hash = hashlib.sha256(output.content.encode("utf-8")).hexdigest()
        identity = f"{original.id}:{content_hash}".encode("utf-8")
        replacement_id = f"art_repair_{hashlib.sha256(identity).hexdigest()[:20]}"
        discovery = output.metadata.get("source_discovery", {})
        discovered_date = self._parse_search_date(discovery.get("published_date"))
        existing = self.db.get(Article, replacement_id)
        if existing is not None:
            if discovered_date is None:
                return existing
            metadata = {
                **existing.metadata,
                "original_published_date": original.published_date.isoformat(),
                "replacement_published_date_source": "search_result",
            }
            return existing.model_copy(
                update={
                    "published_date": discovered_date,
                    "metadata": metadata,
                    "updated_at": datetime.now(timezone.utc),
                }
            )
        metadata: Dict[str, object] = {
            **original.metadata,
            "repair_candidate": True,
            "replacement_for_article_id": original.id,
            "repair_dataset_version": self.dataset_version,
            "repair_fetch_metadata": output.metadata,
            "original_url": original.url,
        }
        if discovered_date is not None:
            metadata["original_published_date"] = original.published_date.isoformat()
            metadata["replacement_published_date_source"] = "search_result"
        title = (output.title or "").strip()
        if len(title) < 10:
            title = original.title
        return original.model_copy(
            update={
                "id": replacement_id,
                "title": title[:500],
                "content": output.content,
                "url": output.url or original.url,
                "published_date": discovered_date or original.published_date,
                "word_count": len(output.content.split()),
                "metadata": metadata,
                "created_at": datetime.now(timezone.utc),
                "updated_at": None,
            }
        )

    @staticmethod
    def _parse_search_date(value: object) -> Optional[datetime]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            return None

    def _save_attempt(
        self,
        article: Article,
        action: ArticleRepairAction,
        status: QualityStatus,
        replacement: Optional[Article] = None,
        fetched_url: Optional[str] = None,
        reason_codes: Optional[List[str]] = None,
        metadata: Optional[Dict[str, object]] = None,
    ) -> ArticleRepairRecord:
        attempt = ArticleRepairRecord(
            dataset_version=self.dataset_version,
            source_article_id=article.id,
            replacement_article_id=replacement.id if replacement else None,
            action=action,
            status=status,
            source_url=article.url,
            fetched_url=fetched_url,
            source_content_hash=hashlib.sha256(
                article.content.encode("utf-8")
            ).hexdigest(),
            replacement_content_hash=(
                hashlib.sha256(replacement.content.encode("utf-8")).hexdigest()
                if replacement
                else None
            ),
            reason_codes=reason_codes or [],
            metadata=metadata or {},
        )
        self.db.save(ArticleRepairRecord, attempt)
        return attempt
