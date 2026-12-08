"""Commands for creating and validating versioned benchmark releases."""

import asyncio
import csv
import json
import random
import sys
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Deque, Dict, List, Optional, Set, Tuple

import typer
from rich.console import Console

from src.config import get_config
from src.core.database import GenericDatabase
from src.core.llm import LiteLLMClient
from src.domain.models import (
    Article,
    ArticleQualityRecord,
    Event,
    EventEvidenceVerification,
    QualityStatus,
)
from src.services.dataset_versioning import DatasetVersionService
from src.services.evidence_quality.article_cleaner import (
    CLEANER_PROMPT_VERSION,
    ArticleMarkdownCleaner,
)
from src.services.evidence_quality.event_grounding import (
    EXTRACTOR_PROMPT_VERSION,
    REVISION_ADJUDICATOR_VERSION,
    TERMINAL_VALIDATION_VERSION,
    TRACEABILITY_VERSION,
    VERIFIER_PROMPT_VERSION,
    EventEvidenceExtractor,
    EventEvidenceVerifier,
)
from src.services.evidence_quality.event_eligibility import (
    EVENT_ELIGIBILITY_POLICY_VERSION,
    EventEligibilityService,
)
from src.services.evidence_quality.article_repair import (
    ArticleRepairMappingService,
    ArticleRepairService,
)
from src.services.evidence_quality.orphan_citation import (
    OrphanCitationRoute,
    OrphanCitationService,
)
from src.services.evidence_quality.revision_adjudication import (
    EventRevisionAdjudicationService,
)
from src.services.evidence_quality.llm_client import LiteLLMStructuredClient
from src.services.evidence_quality.service import EvidenceQualityService
from src.tools.collectors.web_fetch import WebFetchTool
from src.tools.collectors.web_search import WebSearchTool


app = typer.Typer(help="Create and validate versioned benchmark datasets.")
console = Console()


def _configure_utf8_streams() -> None:
    """Prevent Unicode crawler logs from aborting collection on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


@app.command("create-v2")
def create_v2(
    source_db: Path = typer.Option(
        Path("combined_new.db"), "--source-db", help="Submitted v1 database"
    ),
    versions_dir: Path = typer.Option(
        Path("data/versions"), "--versions-dir", help="Release directory"
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite", help="Replace existing release snapshots"
    ),
) -> None:
    """Freeze v1 and create a v2.0 working copy with identical questions."""
    versioner = DatasetVersionService(versions_dir)
    v1_db = versions_dir / "v1" / "worldreasoner.db"
    if not v1_db.exists() or overwrite:
        v1 = versioner.create_release(
            source_db=source_db,
            version="v1",
            operations=["immutable snapshot of submitted benchmark"],
            overwrite=overwrite,
        )
        console.print(
            f"[green]Created v1:[/green] {v1['counts'].get('questions', 0)} questions"
        )
    v2 = versioner.create_release(
        source_db=v1_db,
        version="v2.0",
        parent_version="v1",
        operations=["initialized v2.0 working release from immutable v1"],
        overwrite=overwrite,
    )
    console.print(
        f"[green]Created v2.0:[/green] {v2['counts'].get('questions', 0)} questions"
    )


@app.command("refresh-manifest")
def refresh_manifest(
    version: str = typer.Option("v2.0", "--version"),
    versions_dir: Path = typer.Option(Path("data/versions"), "--versions-dir"),
    operation: List[str] = typer.Option(
        [],
        "--operation",
        help="Append a completed operation to the existing manifest",
    ),
    metric_eligibility_policy: Optional[str] = typer.Option(
        None,
        "--metric-eligibility-policy",
    ),
) -> None:
    """Refresh release counts and hashes while preserving recorded provenance."""
    versioner = DatasetVersionService(versions_dir)
    manifest_path = (
        versions_dir / version.lower().replace(".", "_").replace("-", "_")
        / "manifest.json"
    )
    previous = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else {}
    )
    operations = list(previous.get("operations", []))
    for item in operation:
        if item not in operations:
            operations.append(item)
    manifest = versioner.refresh_manifest(
        version,
        operations=operations,
        metric_eligibility_policy=metric_eligibility_policy,
    )
    console.print(
        json.dumps(
            {
                "dataset_version": manifest["dataset_version"],
                "database_sha256": manifest["database_sha256"],
                "questions": manifest["counts"].get("questions", 0),
                "event_metric_eligibility": manifest["counts"].get(
                    "event_metric_eligibility", 0
                ),
                "metric_eligibility_policy": manifest.get(
                    "metric_eligibility_policy"
                ),
            },
            indent=2,
        )
    )


@app.command("normalize-articles")
def normalize_articles(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    event_linked_only: bool = typer.Option(
        True,
        "--event-linked-only/--all-articles",
        help="Prioritize articles cited by hindsight events",
    ),
    limit: Optional[int] = typer.Option(None, "--limit", min=1),
) -> None:
    """Run deterministic normalization and quality diagnostics."""
    db = GenericDatabase(str(db_path))
    service = EvidenceQualityService(db, dataset_version)
    articles = _select_articles(db, event_linked_only, limit)
    flag_counts: dict[str, int] = {}
    for article in articles:
        record = service.process_article(article)
        for flag in record.flags:
            flag_counts[flag.value] = flag_counts.get(flag.value, 0) + 1
    console.print(
        json.dumps(
            {"processed": len(articles), "flag_counts": flag_counts},
            indent=2,
            sort_keys=True,
        )
    )


@app.command("clean-articles")
def clean_articles(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    model: Optional[str] = typer.Option(None, "--model"),
    timeout: int = typer.Option(
        300,
        "--timeout",
        min=1,
        help="Per-request model timeout in seconds",
    ),
    concurrency: int = typer.Option(
        3,
        "--concurrency",
        min=1,
        max=200,
        help="Maximum articles cleaned concurrently",
    ),
    event_linked_only: bool = typer.Option(
        True, "--event-linked-only/--all-articles"
    ),
    limit: int = typer.Option(10, "--limit", min=1),
    force: bool = typer.Option(
        False, "--force", help="Re-clean records that already have Markdown"
    ),
    selection_file: Optional[Path] = typer.Option(
        None,
        "--selection-file",
        help="Process article IDs from a newline-delimited selection file",
    ),
    usage_report: Optional[Path] = typer.Option(
        None,
        "--usage-report",
        help="Write token counts, estimated cost, and timing as JSON",
    ),
    allow_model_content: bool = typer.Option(
        False,
        "--allow-model-content",
        help="Acknowledge that stored article text is sent to the model endpoint",
    ),
) -> None:
    """Produce human-readable Markdown for a bounded article batch."""
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content after reviewing the configured model endpoint"
        )
    failures = asyncio.run(
        _clean_articles(
            db_path=db_path,
            dataset_version=dataset_version,
            model=model,
            timeout=timeout,
            concurrency=concurrency,
            event_linked_only=event_linked_only,
            limit=limit,
            force=force,
            selection_file=selection_file,
            usage_report=usage_report,
        )
    )
    if failures:
        raise typer.Exit(1)


@app.command("validate-events")
def validate_events(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    extractor_model: Optional[str] = typer.Option(None, "--extractor-model"),
    verifier_model: str = typer.Option(
        ..., "--verifier-model", help="Prefer a different model family from pass A"
    ),
    event_id: Optional[str] = typer.Option(
        None, "--event", help="Validate one specific event ID"
    ),
    selection_file: Optional[Path] = typer.Option(
        None,
        "--selection-file",
        help="Validate event::article pairs from a newline-delimited file",
    ),
    all_sources: bool = typer.Option(
        False,
        "--all-sources",
        help="Validate every cited source instead of only the primary source",
    ),
    allow_orphan_recovery_candidates: bool = typer.Option(
        False,
        "--allow-orphan-recovery-candidates",
        help="Allow explicitly staged, event-scoped recovery candidates",
    ),
    limit: int = typer.Option(10, "--limit", min=1),
    sampling: str = typer.Option(
        "sequential",
        "--sampling",
        help="Pair selection: sequential or question-stratified",
    ),
    sample_seed: int = typer.Option(
        20261003,
        "--sample-seed",
        help="Reproducible seed for question-stratified sampling",
    ),
    concurrency: int = typer.Option(
        3,
        "--concurrency",
        min=1,
        max=50,
        help="Maximum event-source pairs validated concurrently",
    ),
    usage_report: Optional[Path] = typer.Option(
        None,
        "--usage-report",
        help="Write token counts, estimated cost, outcomes, and timing as JSON",
    ),
    force: bool = typer.Option(
        False, "--force", help="Revalidate pairs with existing v2 decisions"
    ),
    allow_model_content: bool = typer.Option(
        False,
        "--allow-model-content",
        help="Acknowledge that event and article text is sent to model endpoints",
    ),
) -> None:
    """Run exact evidence extraction and independent event verification."""
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content after reviewing the configured model endpoints"
        )
    failures = asyncio.run(
        _validate_events(
            db_path=db_path,
            dataset_version=dataset_version,
            extractor_model=extractor_model,
            verifier_model=verifier_model,
            event_id=event_id,
            selection_file=selection_file,
            all_sources=all_sources,
            allow_orphan_recovery_candidates=allow_orphan_recovery_candidates,
            limit=limit,
            sampling=sampling,
            sample_seed=sample_seed,
            concurrency=concurrency,
            usage_report=usage_report,
            force=force,
        )
    )
    if failures:
        raise typer.Exit(1)


@app.command("repair-articles")
def repair_articles(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    limit: int = typer.Option(10, "--limit", min=1),
    concurrency: int = typer.Option(3, "--concurrency", min=1, max=20),
    timeout: int = typer.Option(45, "--timeout", min=1),
    max_attempts: int = typer.Option(
        3,
        "--max-attempts",
        min=1,
        help="Maximum persisted attempts per source article",
    ),
    usage_report: Optional[Path] = typer.Option(None, "--report"),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Persist repair attempts and replacement candidates",
    ),
) -> None:
    """Repair high-impact blocked article snapshots without relinking events."""
    _configure_utf8_streams()
    failures = asyncio.run(
        _repair_articles(
            db_path=db_path,
            dataset_version=dataset_version,
            limit=limit,
            concurrency=concurrency,
            timeout=timeout,
            max_attempts=max_attempts,
            usage_report=usage_report,
            apply=apply,
        )
    )
    if failures:
        raise typer.Exit(1)


@app.command("apply-article-repair-mappings")
def apply_article_repair_mappings(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Optional[Path] = typer.Option(
        None,
        "--report",
        help="Write the mapping application report as JSON",
    ),
    validation_selection: Optional[Path] = typer.Option(
        None,
        "--validation-selection",
        help="Write affected event::article pairs for validate-events",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Apply cleanup-approved mappings to v2 event citations",
    ),
) -> None:
    """Apply cleanup-approved source replacements with citation lineage."""
    db = GenericDatabase(str(db_path))
    service = ArticleRepairMappingService(db, dataset_version)
    approved_source_mappings = len(service.approved_mappings())
    plan = service.plan()
    updates = service.apply() if apply else plan
    non_outcome_event_ids = {
        event.id for event in db.get_many(Event) if not event.is_outcome
    }
    pair_ids = sorted(
        {
            f'{update["event_id"]}::{mapping["replacement_article_id"]}'
            for update in updates
            if update["event_id"] in non_outcome_event_ids
            for mapping in update["mappings"]
        }
    )
    result = {
        "artifact": "article-repair-mapping-application",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "approved_source_mappings": approved_source_mappings,
        "affected_events": len(updates),
        "citation_replacements": sum(
            len(update["mappings"]) for update in updates
        ),
        "validation_pairs": len(pair_ids),
        "updates": updates,
    }
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        console.print(f"Report: {report}")
    if validation_selection:
        validation_selection.parent.mkdir(parents=True, exist_ok=True)
        validation_selection.write_text(
            "\n".join(pair_ids) + ("\n" if pair_ids else ""),
            encoding="utf-8",
        )
        console.print(f"Validation selection: {validation_selection}")
    console.print(
        json.dumps(
            {key: value for key, value in result.items() if key != "updates"},
            indent=2,
        )
    )


@app.command("repair-orphan-citations")
def repair_orphan_citations(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    revision_queue: Path = typer.Option(..., "--revision-queue"),
    recovery_queue: Path = typer.Option(..., "--recovery-queue"),
    apply_safe: bool = typer.Option(
        False,
        "--apply-safe",
        help="Remove orphan IDs only when another cited source is accepted",
    ),
) -> None:
    """Repair accepted orphan citations and emit typed follow-up queues."""
    db = GenericDatabase(str(db_path))
    service = OrphanCitationService(db, dataset_version)
    classified = service.classify()
    safe_plan = service.safe_repair_plan()
    applied = service.apply_safe_repairs() if apply_safe else []
    revisions = [
        item
        for item in classified
        if item["route"] == OrphanCitationRoute.REVISION_ALTERNATIVE.value
    ]
    recoveries = [
        item
        for item in classified
        if item["route"] == OrphanCitationRoute.EVENT_SOURCE_RECOVERY.value
    ]
    route_counts = Counter(item["route"] for item in classified)
    result = {
        "artifact": "orphan-citation-repair",
        "mode": "apply_safe" if apply_safe else "dry_run",
        "dataset_version": dataset_version,
        "affected_events": len(classified),
        "missing_references": sum(
            len(item["missing_article_ids"]) for item in classified
        ),
        "unique_missing_article_ids": len(
            {
                article_id
                for item in classified
                for article_id in item["missing_article_ids"]
            }
        ),
        "route_counts": dict(sorted(route_counts.items())),
        "safe_repairs_planned": len(safe_plan),
        "safe_repairs_applied": len(applied),
        "revision_queue_items": len(revisions),
        "recovery_queue_items": len(recoveries),
        "updates": applied if apply_safe else safe_plan,
    }
    for path, artifact, items in (
        (revision_queue, "orphan-citation-revision-queue", revisions),
        (recovery_queue, "orphan-citation-recovery-queue", recoveries),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "artifact": artifact,
                    "dataset_version": dataset_version,
                    "items": items,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {key: value for key, value in result.items() if key != "updates"},
            indent=2,
        )
    )


@app.command("plan-event-freeze")
def plan_event_freeze(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    eligibility_output: Path = typer.Option(..., "--eligibility-output"),
    revision_queue: Path = typer.Option(..., "--revision-queue"),
    recovery_queue: Path = typer.Option(..., "--recovery-queue"),
    ker_recovery_selection: Optional[Path] = typer.Option(
        None,
        "--ker-recovery-selection",
        help="Write event IDs for orphan recoveries that enter the current KER set",
    ),
    key_event_top_k: int = typer.Option(5, "--key-event-top-k", min=1),
    key_event_min_score: float = typer.Option(
        0.20, "--key-event-min-score", min=0.0, max=1.0
    ),
    policy_version: str = typer.Option(
        EVENT_ELIGIBILITY_POLICY_VERSION, "--policy-version"
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Append the proposed eligibility revision to the working dataset",
    ),
) -> None:
    """Plan KER eligibility and emit prioritized orphan-resolution queues."""
    db = GenericDatabase(str(db_path))
    service = EventEligibilityService(db, dataset_version)
    records = service.plan(
        key_event_top_k=key_event_top_k,
        key_event_min_score=key_event_min_score,
        policy_version=policy_version,
    )
    if apply:
        service.apply(records)
    revisions, recoveries = service.prioritized_orphan_queues(records)
    summary = service.summarize(records)
    result = {
        "artifact": "event-freeze-plan",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "policy_version": policy_version,
        "key_event_top_k": key_event_top_k,
        "key_event_min_score": key_event_min_score,
        **summary,
        "revision_queue_items": len(revisions),
        "revision_key_events": sum(bool(item["is_key_event"]) for item in revisions),
        "recovery_queue_items": len(recoveries),
        "recovery_key_events": sum(bool(item["is_key_event"]) for item in recoveries),
    }
    outputs = (
        (
            eligibility_output,
            "event-metric-eligibility-plan",
            [record.model_dump(mode="json") for record in records],
        ),
        (revision_queue, "event-revision-adjudication-queue", revisions),
        (recovery_queue, "event-source-recovery-priority-queue", recoveries),
    )
    for path, artifact, items in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "artifact": artifact,
                    "dataset_version": dataset_version,
                    "policy_version": policy_version,
                    "items": items,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if ker_recovery_selection:
        ker_recovery_selection.parent.mkdir(parents=True, exist_ok=True)
        event_ids = [
            str(item["event_id"]) for item in recoveries if item["is_key_event"]
        ]
        ker_recovery_selection.write_text(
            "\n".join(event_ids) + ("\n" if event_ids else ""),
            encoding="utf-8",
        )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(json.dumps(result, indent=2))


@app.command("apply-event-revision-adjudication")
def apply_event_revision_adjudication(
    decisions: Path = typer.Option(..., "--decisions"),
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    validation_selection: Path = typer.Option(..., "--validation-selection"),
    recovery_queue: Path = typer.Option(..., "--recovery-queue"),
    actor: str = typer.Option(..., "--actor"),
    allow_partial: bool = typer.Option(
        False,
        "--allow-partial",
        help="Apply a reviewed subset; unresolved events remain pending",
    ),
    apply: bool = typer.Option(False, "--apply"),
) -> None:
    """Apply complete researcher adjudication and emit required follow-up work."""
    with decisions.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    db = GenericDatabase(str(db_path))
    service = EventEligibilityService(db, dataset_version)
    operations = service.plan_revision_adjudication(
        rows,
        require_complete=not allow_partial,
    )
    result = (
        service.apply_revision_adjudication(operations, actor=actor)
        if apply
        else {
            "applied": [],
            "validation_pairs": [
                {
                    "event_id": item["event_id"],
                    "article_id": item["selected_article_id"],
                    "pair_id": (
                        f'{item["event_id"]}::{item["selected_article_id"]}'
                    ),
                }
                for item in operations
                if item["decision"] == "approve_revision"
            ],
            "recovery_items": [
                item
                for item in operations
                if item["decision"] in {"reject_revision", "needs_source"}
            ],
        }
    )
    pair_ids = [str(item["pair_id"]) for item in result["validation_pairs"]]
    validation_selection.parent.mkdir(parents=True, exist_ok=True)
    validation_selection.write_text(
        "\n".join(pair_ids) + ("\n" if pair_ids else ""),
        encoding="utf-8",
    )
    recovery_queue.parent.mkdir(parents=True, exist_ok=True)
    recovery_queue.write_text(
        json.dumps(
            {
                "artifact": "post-adjudication-source-recovery-queue",
                "dataset_version": dataset_version,
                "items": result["recovery_items"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    summary = {
        "artifact": "event-revision-adjudication-application",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "decisions": len(operations),
        "approved_revisions": sum(
            item["decision"] == "approve_revision" for item in operations
        ),
        "semantic_exclusions": sum(
            item["decision"] == "exclude_semantic_revision"
            for item in operations
        ),
        "source_recovery_routes": len(result["recovery_items"]),
        "validation_pairs": len(result["validation_pairs"]),
        "applied_mutations": len(result["applied"]),
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps({**summary, "operations": operations}, indent=2) + "\n",
        encoding="utf-8",
    )
    console.print(json.dumps(summary, indent=2))


@app.command("finalize-unresolved-events")
def finalize_unresolved_events(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    actor: str = typer.Option(..., "--actor"),
    include_key_events: bool = typer.Option(
        False,
        "--include-key-events",
        help="Also exclude unresolved events in the locked KER set",
    ),
    apply: bool = typer.Option(False, "--apply"),
) -> None:
    """Close unresolved event states with auditable metric exclusions."""
    db = GenericDatabase(str(db_path))
    service = EventEligibilityService(db, dataset_version)
    operations = service.finalize_pending(
        actor=actor,
        include_key_events=include_key_events,
        apply=apply,
    )
    result = {
        "artifact": "unresolved-event-finalization",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "include_key_events": include_key_events,
        "terminal_events": len(operations),
        "key_events": sum(bool(item["is_key_event"]) for item in operations),
        "prior_status_counts": dict(
            sorted(Counter(str(item["before_status"]) for item in operations).items())
        ),
        "operations": operations,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {key: value for key, value in result.items() if key != "operations"},
            indent=2,
        )
    )


@app.command("apply-orphan-source-recoveries")
def apply_orphan_source_recoveries(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    apply: bool = typer.Option(False, "--apply"),
) -> None:
    """Relink only event-scoped recovery candidates accepted by grounding."""
    db = GenericDatabase(str(db_path))
    service = OrphanCitationService(db, dataset_version)
    plan = service.grounded_recovery_plan()
    updates = service.apply_grounded_recoveries() if apply else plan
    result = {
        "artifact": "orphan-source-recovery-application",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "accepted_recoveries": len(updates),
        "repaired_references": sum(
            len(item["missing_article_ids"]) for item in updates
        ),
        "updates": updates,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {key: value for key, value in result.items() if key != "updates"},
            indent=2,
        )
    )


@app.command("finalize-orphan-source-recoveries")
def finalize_orphan_source_recoveries(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    report: Path = typer.Option(..., "--report"),
    reason_code: str = typer.Option(..., "--reason-code"),
    actor: str = typer.Option(..., "--actor"),
    apply: bool = typer.Option(False, "--apply"),
) -> None:
    """Close exhausted orphan recoveries with explicit metric exclusions."""
    db = GenericDatabase(str(db_path))
    service = OrphanCitationService(db, dataset_version)
    plan = service.terminal_recovery_plan(reason_code)
    updates = (
        service.apply_terminal_recoveries(reason_code, actor) if apply else plan
    )
    counts = Counter(str(item["after"]["metric_status"]) for item in updates)
    result = {
        "artifact": "orphan-source-recovery-terminalization",
        "mode": "apply" if apply else "dry_run",
        "dataset_version": dataset_version,
        "terminal_events": len(updates),
        "removed_missing_references": sum(
            len(item["missing_article_ids"]) for item in updates
        ),
        "status_counts": dict(sorted(counts.items())),
        "updates": updates,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {key: value for key, value in result.items() if key != "updates"},
            indent=2,
        )
    )


@app.command("adjudicate-ker-revisions")
def adjudicate_ker_revisions(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    model: str = typer.Option(..., "--model"),
    report: Path = typer.Option(..., "--report"),
    review_queue: Path = typer.Option(..., "--review-queue"),
    confidence_threshold: float = typer.Option(
        0.90, "--confidence-threshold", min=0.0, max=1.0
    ),
    limit: int = typer.Option(400, "--limit", min=1),
    concurrency: int = typer.Option(10, "--concurrency", min=1, max=30),
    apply_auto_approved: bool = typer.Option(False, "--apply-auto-approved"),
    allow_model_content: bool = typer.Option(False, "--allow-model-content"),
) -> None:
    """Independently adjudicate evidence-backed revisions for KER events."""
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content after reviewing the configured model endpoint"
        )
    failures = asyncio.run(
        _adjudicate_ker_revisions(
            db_path=db_path,
            dataset_version=dataset_version,
            model=model,
            report=report,
            review_queue=review_queue,
            confidence_threshold=confidence_threshold,
            limit=limit,
            concurrency=concurrency,
            apply_auto_approved=apply_auto_approved,
        )
    )
    if failures:
        raise typer.Exit(1)


@app.command("export-ker-revision-queue")
def export_ker_revision_queue(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    output: Path = typer.Option(..., "--output"),
) -> None:
    """Export pending KER revision proposals without model calls or mutations."""
    db = GenericDatabase(str(db_path))
    service = EventRevisionAdjudicationService(db, dataset_version, None)
    items = [service.queue_item(item) for item in service.ker_revision_candidates()]
    result = {
        "artifact": "ker-revision-candidate-queue",
        "dataset_version": dataset_version,
        "items": items,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {
                "artifact": result["artifact"],
                "dataset_version": dataset_version,
                "items": len(items),
                "conflicting_proposals": sum(
                    bool(item["conflicting_proposals"]) for item in items
                ),
            },
            indent=2,
        )
    )


@app.command("backfill-ker-revision-titles")
def backfill_ker_revision_titles(
    input_queue: Path = typer.Option(..., "--input"),
    output: Path = typer.Option(..., "--output"),
    model: str = typer.Option(..., "--model"),
    concurrency: int = typer.Option(12, "--concurrency", min=1, max=30),
    allow_model_content: bool = typer.Option(False, "--allow-model-content"),
) -> None:
    """Add model-generated titles to an exported revision queue."""
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content after reviewing the configured model endpoint"
        )
    failures = asyncio.run(
        _backfill_ker_revision_titles(
            input_queue=input_queue,
            output=output,
            model=model,
            concurrency=concurrency,
        )
    )
    if failures:
        raise typer.Exit(1)


async def _backfill_ker_revision_titles(
    input_queue: Path,
    output: Path,
    model: str,
    concurrency: int,
) -> int:
    payload = json.loads(input_queue.read_text(encoding="utf-8"))
    items = list(payload.get("items", []))
    config = get_config().llm.model_copy(update={"model": model})
    raw_llm = LiteLLMClient(config)
    llm = LiteLLMStructuredClient(raw_llm)
    service = EventRevisionAdjudicationService(
        GenericDatabase(":memory:"), "title-backfill", llm
    )
    semaphore = asyncio.Semaphore(concurrency)
    failures: List[Dict[str, str]] = []
    started = time.perf_counter()

    async def generate(index: int, item: Dict[str, object]) -> None:
        if item.get("proposed_title"):
            return
        event_id = str(item.get("event_id") or "unknown")
        claim = str(item.get("proposed_claim") or "").strip()
        if not claim:
            failures.append(
                {"event_id": event_id, "error": "missing proposed claim"}
            )
            return
        async with semaphore:
            try:
                item["proposed_title"] = await service.propose_title(
                    current_title=str(item.get("event_title") or ""),
                    proposed_claim=claim,
                )
                console.print(f"[{index}/{len(items)}] titled {event_id}")
            except Exception as error:
                failures.append(
                    {
                        "event_id": event_id,
                        "error": f"{type(error).__name__}: {error}",
                    }
                )
                console.print(
                    f"[{index}/{len(items)}] [red]failed[/red] {event_id}: "
                    f"{type(error).__name__}: {error}"
                )

    await asyncio.gather(
        *(generate(index, item) for index, item in enumerate(items, 1))
    )
    result = {
        **payload,
        "artifact": "model-titled-ker-revision-queue",
        "title_model": model,
        "title_generation": {
            "source_queue": str(input_queue),
            "items": len(items),
            "titled_items": sum(bool(item.get("proposed_title")) for item in items),
            "failed_items": len(failures),
            "concurrency": concurrency,
            "wall_seconds": round(time.perf_counter() - started, 3),
            "usage": raw_llm.get_usage_report(),
            "failures": failures,
        },
        "items": items,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(json.dumps(result["title_generation"], indent=2))
    return len(failures)


async def _adjudicate_ker_revisions(
    db_path: Path,
    dataset_version: str,
    model: str,
    report: Path,
    review_queue: Path,
    confidence_threshold: float,
    limit: int,
    concurrency: int,
    apply_auto_approved: bool,
) -> int:
    db = GenericDatabase(str(db_path))
    config = get_config().llm.model_copy(update={"model": model})
    raw_llm = LiteLLMClient(config)
    llm = LiteLLMStructuredClient(raw_llm)
    service = EventRevisionAdjudicationService(db, dataset_version, llm)
    all_candidates = service.ker_revision_candidates()[:limit]
    outcomes: List[Dict[str, object]] = []
    if report.exists():
        try:
            prior = json.loads(report.read_text(encoding="utf-8"))
            if (
                prior.get("artifact") == "ker-revision-adjudication"
                and prior.get("dataset_version") == dataset_version
                and prior.get("model") == model
                and prior.get("prompt_version") == REVISION_ADJUDICATOR_VERSION
            ):
                outcomes = list(prior.get("outcomes", []))
        except (json.JSONDecodeError, OSError):
            outcomes = []
    completed_ids = {str(item["event_id"]) for item in outcomes}
    candidates = [
        candidate
        for candidate in all_candidates
        if str(candidate["event"].id) not in completed_ids
    ]
    semaphore = asyncio.Semaphore(concurrency)
    failures: List[Dict[str, str]] = []
    started = time.perf_counter()

    def write_checkpoint(status: str) -> None:
        checkpoint = {
            "artifact": "ker-revision-adjudication",
            "status": status,
            "dataset_version": dataset_version,
            "model": model,
            "prompt_version": REVISION_ADJUDICATOR_VERSION,
            "selected_events": len(all_candidates),
            "completed_events": len(outcomes),
            "failed_events": len(failures),
            "confidence_threshold": confidence_threshold,
            "usage": raw_llm.get_usage_report(),
            "failures": failures,
            "outcomes": sorted(outcomes, key=lambda item: str(item["event_id"])),
        }
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(checkpoint, indent=2) + "\n", encoding="utf-8")

    async def adjudicate_one(
        index: int, candidate: Dict[str, object]
    ) -> bool:
        event = candidate["event"]
        event_id = event.id if isinstance(event, Event) else "unknown"
        async with semaphore:
            try:
                outcome = await service.adjudicate(
                    candidate,
                    confidence_threshold=confidence_threshold,
                    apply_auto_approved=apply_auto_approved,
                    persist_non_applied=apply_auto_approved,
                )
                outcomes.append(outcome)
                write_checkpoint("running")
                console.print(
                    f"[{index}/{len(candidates)}] {event_id}: "
                    f"{outcome['decision']}"
                    + (" [applied]" if outcome["applied"] else "")
                )
                return True
            except Exception as error:
                failures.append(
                    {
                        "event_id": event_id,
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                )
                write_checkpoint("running")
                console.print(
                    f"[{index}/{len(candidates)}] [red]failed[/red] {event_id}: "
                    f"{type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(
            adjudicate_one(index, candidate)
            for index, candidate in enumerate(candidates, 1)
        )
    )
    outcomes.sort(key=lambda item: str(item["event_id"]))
    unresolved = [item for item in outcomes if not item["applied"]]
    candidates_by_id = {
        str(candidate["event"].id): candidate for candidate in all_candidates
    }
    review_items = []
    for outcome in unresolved:
        candidate = candidates_by_id.get(str(outcome["event_id"]))
        if candidate is None:
            continue
        item = service.queue_item(candidate)
        if outcome.get("revised_title"):
            item["proposed_title"] = outcome["revised_title"]
        item["model_adjudication"] = outcome
        review_items.append(item)
    review_queue.parent.mkdir(parents=True, exist_ok=True)
    review_queue.write_text(
        json.dumps(
            {
                "artifact": "ker-revision-human-review-queue",
                "dataset_version": dataset_version,
                "items": review_items,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    usage = raw_llm.get_usage_report()
    decision_counts = Counter(str(item["decision"]) for item in outcomes)
    summary = {
        "artifact": "ker-revision-adjudication",
        "dataset_version": dataset_version,
        "model": model,
        "prompt_version": REVISION_ADJUDICATOR_VERSION,
        "status": "complete" if not failures else "complete_with_failures",
        "selected_events": len(all_candidates),
        "succeeded_events": len(outcomes),
        "failed_events": len(failures),
        "applied_events": sum(bool(item["applied"]) for item in outcomes),
        "human_review_events": len(unresolved),
        "decision_counts": dict(sorted(decision_counts.items())),
        "confidence_threshold": confidence_threshold,
        "wall_seconds": round(time.perf_counter() - started, 3),
        "usage": usage,
        "failures": failures,
        "outcomes": outcomes,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    console.print(
        json.dumps(
            {key: value for key, value in summary.items() if key != "outcomes"},
            indent=2,
        )
    )
    return results.count(False)


@app.command("discover-article-replacements")
def discover_article_replacements(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    limit: int = typer.Option(20, "--limit", min=1),
    concurrency: int = typer.Option(4, "--concurrency", min=1, max=20),
    timeout: int = typer.Option(45, "--timeout", min=1),
    max_candidates: int = typer.Option(3, "--max-candidates", min=1, max=10),
    minimum_title_similarity: float = typer.Option(
        0.86,
        "--minimum-title-similarity",
        min=0.0,
        max=1.0,
    ),
    report: Optional[Path] = typer.Option(None, "--report"),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Persist discovered candidates and terminal deferrals",
    ),
) -> None:
    """Discover high-confidence replacements for unresolved article sources."""
    _configure_utf8_streams()
    failures = asyncio.run(
        _discover_article_replacements(
            db_path=db_path,
            dataset_version=dataset_version,
            limit=limit,
            concurrency=concurrency,
            timeout=timeout,
            max_candidates=max_candidates,
            minimum_title_similarity=minimum_title_similarity,
            report=report,
            apply=apply,
        )
    )
    if failures:
        raise typer.Exit(1)


@app.command("discover-orphan-event-sources")
def discover_orphan_event_sources(
    db_path: Path = typer.Option(
        Path("data/versions/v2_0/worldreasoner.db"), "--db"
    ),
    dataset_version: str = typer.Option("v2.0", "--version"),
    recovery_queue: Path = typer.Option(..., "--recovery-queue"),
    report: Path = typer.Option(..., "--report"),
    cleanup_selection: Path = typer.Option(..., "--cleanup-selection"),
    pair_selection: Path = typer.Option(..., "--pair-selection"),
    event_selection: Optional[Path] = typer.Option(
        None,
        "--event-selection",
        help="Restrict discovery to event IDs in a newline-delimited file",
    ),
    retry_staged: bool = typer.Option(
        False,
        "--retry-staged",
        help="Retry selected events that already have staged recovery candidates",
    ),
    limit: int = typer.Option(10, "--limit", min=1),
    concurrency: int = typer.Option(3, "--concurrency", min=1, max=20),
    timeout: int = typer.Option(45, "--timeout", min=1),
    max_candidates: int = typer.Option(5, "--max-candidates", min=1, max=10),
) -> None:
    """Search and stage deterministic-gate-passing sources for orphan events."""
    _configure_utf8_streams()
    failures = asyncio.run(
        _discover_orphan_event_sources(
            db_path=db_path,
            dataset_version=dataset_version,
            recovery_queue=recovery_queue,
            report=report,
            cleanup_selection=cleanup_selection,
            pair_selection=pair_selection,
            event_selection=event_selection,
            retry_staged=retry_staged,
            limit=limit,
            concurrency=concurrency,
            timeout=timeout,
            max_candidates=max_candidates,
        )
    )
    if failures:
        raise typer.Exit(1)


async def _discover_orphan_event_sources(
    db_path: Path,
    dataset_version: str,
    recovery_queue: Path,
    report: Path,
    cleanup_selection: Path,
    pair_selection: Path,
    event_selection: Optional[Path],
    retry_staged: bool,
    limit: int,
    concurrency: int,
    timeout: int,
    max_candidates: int,
) -> int:
    payload = json.loads(recovery_queue.read_text(encoding="utf-8"))
    items = list(payload.get("items", []))
    db = GenericDatabase(str(db_path))
    service = OrphanCitationService(db, dataset_version)
    existing_event_ids = {
        event_id
        for article in db.get_many(Article)
        for event_id in article.metadata.get("orphan_recovery_for_event_ids", [])
        if isinstance(event_id, str)
    }
    selected = _select_orphan_recovery_items(
        items,
        existing_event_ids=existing_event_ids,
        event_selection=event_selection,
        retry_staged=retry_staged,
        limit=limit,
    )
    searcher = WebSearchTool()
    if not searcher.backend_available():
        raise RuntimeError("Structured search backend is unavailable")
    fetcher = WebFetchTool()
    semaphore = asyncio.Semaphore(concurrency)
    outcomes: List[Dict[str, object]] = []
    started = time.perf_counter()

    async def discover_one(index: int, item: Dict[str, object]) -> bool:
        async with semaphore:
            event = db.get(Event, str(item["event_id"]))
            if event is None:
                outcomes.append(
                    {
                        "event_id": item["event_id"],
                        "status": "unknown_event",
                    }
                )
                return False
            try:
                outcome = await service.discover_event_source(
                    event,
                    searcher,
                    fetcher,
                    timeout=timeout,
                    max_candidates=max_candidates,
                )
                outcomes.append(outcome)
                console.print(
                    f"[{index}/{len(selected)}] {event.id}: {outcome['status']}"
                )
                return True
            except Exception as error:
                outcomes.append(
                    {
                        "event_id": event.id,
                        "status": "unhandled_failure",
                        "error": f"{type(error).__name__}: {error}",
                    }
                )
                console.print(
                    f"[{index}/{len(selected)}] [red]failed[/red] {event.id}: "
                    f"{type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(discover_one(index, item) for index, item in enumerate(selected, 1))
    )
    staged = [
        item for item in outcomes if item.get("candidate_article_id")
    ]
    article_ids = sorted(
        {str(item["candidate_article_id"]) for item in staged}
    )
    pair_ids = sorted(
        {
            f'{item["event_id"]}::{item["candidate_article_id"]}'
            for item in staged
        }
    )
    cleanup_selection.parent.mkdir(parents=True, exist_ok=True)
    cleanup_selection.write_text(
        "\n".join(article_ids) + ("\n" if article_ids else ""),
        encoding="utf-8",
    )
    pair_selection.parent.mkdir(parents=True, exist_ok=True)
    pair_selection.write_text(
        "\n".join(pair_ids) + ("\n" if pair_ids else ""),
        encoding="utf-8",
    )
    result = {
        "artifact": "orphan-event-source-discovery",
        "dataset_version": dataset_version,
        "selected_events": len(selected),
        "successful_executions": results.count(True),
        "failed_executions": results.count(False),
        "staged_candidates": len(staged),
        "unique_candidate_articles": len(article_ids),
        "wall_seconds": round(time.perf_counter() - started, 3),
        "concurrency": concurrency,
        "max_candidates": max_candidates,
        "status_counts": dict(
            sorted(Counter(str(item["status"]) for item in outcomes).items())
        ),
        "outcomes": outcomes,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    console.print(json.dumps({**result, "outcomes": "omitted"}, indent=2))
    return results.count(False)


def _select_orphan_recovery_items(
    items: List[Dict[str, object]],
    existing_event_ids: set[str],
    event_selection: Optional[Path],
    retry_staged: bool,
    limit: int,
) -> List[Dict[str, object]]:
    """Select recovery rows deterministically, preserving explicit file order."""
    by_event_id = {str(item["event_id"]): item for item in items}
    if event_selection is not None:
        requested = [
            line.strip()
            for line in event_selection.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        unknown = [event_id for event_id in requested if event_id not in by_event_id]
        if unknown:
            raise ValueError(
                "Event selection contains IDs outside the recovery queue: "
                + ", ".join(unknown)
            )
        candidates = [by_event_id[event_id] for event_id in requested]
    else:
        candidates = items
    if not retry_staged:
        candidates = [
            item
            for item in candidates
            if str(item["event_id"]) not in existing_event_ids
        ]
    return candidates[:limit]


async def _discover_article_replacements(
    db_path: Path,
    dataset_version: str,
    limit: int,
    concurrency: int,
    timeout: int,
    max_candidates: int,
    minimum_title_similarity: float,
    report: Optional[Path],
    apply: bool,
) -> int:
    db = GenericDatabase(str(db_path))
    service = ArticleRepairService(db, dataset_version, WebFetchTool())
    attempted = service.source_discovery_attempted_sources()
    candidates = [
        row
        for row in service.blocked_event_articles()
        if row[0].id not in attempted
    ][:limit]
    plan = [
        {
            "article_id": article.id,
            "title": article.title,
            "event_references": references,
        }
        for article, _, references in candidates
    ]
    if not apply:
        console.print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0
    if not candidates:
        console.print("No unresolved article sources require discovery.")
        return 0

    searcher = WebSearchTool()
    if not searcher.backend_available():
        raise RuntimeError(
            "Structured search backend is unavailable; no discovery decisions "
            "were persisted"
        )
    semaphore = asyncio.Semaphore(concurrency)
    outcomes: List[Dict[str, object]] = []
    started = time.perf_counter()

    async def discover_one(
        index: int,
        article: Article,
        references: int,
    ) -> bool:
        async with semaphore:
            try:
                result = await service.discover_replacement(
                    article,
                    searcher,
                    timeout=timeout,
                    max_candidates=max_candidates,
                    minimum_title_similarity=minimum_title_similarity,
                )
                outcomes.append(
                    {
                        "article_id": article.id,
                        "event_references": references,
                        "action": result.action.value,
                        "status": result.status.value,
                        "replacement_article_id": result.replacement_article_id,
                        "article_repair_record_id": result.id,
                        "reason_codes": result.reason_codes,
                    }
                )
                console.print(
                    f"[{index}/{len(candidates)}] {article.id}: "
                    f"{result.action.value}/{result.status.value}"
                )
                return True
            except Exception as error:
                outcomes.append(
                    {
                        "article_id": article.id,
                        "event_references": references,
                        "action": "unhandled_failure",
                        "status": "failed",
                        "error": f"{type(error).__name__}: {error}",
                    }
                )
                console.print(
                    f"[{index}/{len(candidates)}] [red]failed[/red] "
                    f"{article.id}: {type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(
            discover_one(index, article, references)
            for index, (article, _, references) in enumerate(candidates, 1)
        )
    )
    result = {
        "artifact": "article-source-discovery-report",
        "dataset_version": dataset_version,
        "selected_articles": len(candidates),
        "successful_executions": results.count(True),
        "failed_executions": results.count(False),
        "wall_seconds": round(time.perf_counter() - started, 3),
        "concurrency": concurrency,
        "max_candidates": max_candidates,
        "minimum_title_similarity": minimum_title_similarity,
        "action_counts": dict(
            sorted(Counter(str(row["action"]) for row in outcomes).items())
        ),
        "status_counts": dict(
            sorted(Counter(str(row["status"]) for row in outcomes).items())
        ),
        "outcomes": outcomes,
    }
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        console.print(f"Report: {report}")
    return results.count(False)


async def _repair_articles(
    db_path: Path,
    dataset_version: str,
    limit: int,
    concurrency: int,
    timeout: int,
    max_attempts: int,
    usage_report: Optional[Path],
    apply: bool,
) -> int:
    db = GenericDatabase(str(db_path))
    service = ArticleRepairService(db, dataset_version, WebFetchTool())
    staged = service.current_staged_sources()
    attempt_counts = service.source_attempt_counts()
    candidates = [
        row
        for row in service.blocked_event_articles()
        if row[0].id not in staged
        and attempt_counts[row[0].id] < max_attempts
    ][:limit]
    plan = [
        {
            "article_id": article.id,
            "event_references": references,
            "url": article.url,
            "quality_flags": [flag.value for flag in record.flags],
        }
        for article, record, references in candidates
    ]
    if not apply:
        console.print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0
    if not candidates:
        console.print("No blocked article snapshots require repair.")
        return 0

    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(concurrency)
    outcomes: List[Dict[str, object]] = []

    async def repair_one(
        index: int,
        article: Article,
        record: ArticleQualityRecord,
        references: int,
    ) -> bool:
        async with semaphore:
            try:
                result = await service.repair(article, record, timeout)
                outcomes.append(
                    {
                        "article_id": article.id,
                        "event_references": references,
                        "action": result.action.value,
                        "status": result.status.value,
                        "replacement_article_id": result.replacement_article_id,
                        "reason_codes": result.reason_codes,
                    }
                )
                console.print(
                    f"[{index}/{len(candidates)}] {article.id}: "
                    f"{result.action.value}/{result.status.value}"
                )
                return result.status != QualityStatus.FAILED
            except Exception as error:
                outcomes.append(
                    {
                        "article_id": article.id,
                        "event_references": references,
                        "action": "unhandled_failure",
                        "status": "failed",
                        "error": f"{type(error).__name__}: {error}",
                    }
                )
                console.print(
                    f"[{index}/{len(candidates)}] [red]failed[/red] "
                    f"{article.id}: {type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(
            repair_one(index, article, record, references)
            for index, (article, record, references) in enumerate(candidates, 1)
        )
    )
    elapsed = time.perf_counter() - started
    report = {
        "artifact": "article-repair-run-report",
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": round(elapsed, 3),
        "dataset_version": dataset_version,
        "selected_articles": len(candidates),
        "successful_attempts": results.count(True),
        "failed_attempts": results.count(False),
        "concurrency": concurrency,
        "max_attempts": max_attempts,
        "action_counts": dict(
            sorted(Counter(str(row["action"]) for row in outcomes).items())
        ),
        "status_counts": dict(
            sorted(Counter(str(row["status"]) for row in outcomes).items())
        ),
        "outcomes": outcomes,
    }
    if usage_report:
        usage_report.parent.mkdir(parents=True, exist_ok=True)
        usage_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        console.print(f"Report: {usage_report}")
    return results.count(False)


async def _clean_articles(
    db_path: Path,
    dataset_version: str,
    model: Optional[str],
    timeout: int,
    concurrency: int,
    event_linked_only: bool,
    limit: int,
    force: bool,
    selection_file: Optional[Path] = None,
    usage_report: Optional[Path] = None,
) -> int:
    db = GenericDatabase(str(db_path))
    config = get_config().llm
    config_updates = {"timeout": timeout}
    if model:
        config_updates["model"] = model
    config = config.model_copy(update=config_updates)
    raw_llm = LiteLLMClient(config)
    llm = LiteLLMStructuredClient(raw_llm)
    service = EvidenceQualityService(
        db,
        dataset_version,
        cleaner=ArticleMarkdownCleaner(
            llm,
            request_concurrency=concurrency,
        ),
    )
    if selection_file:
        selected_ids = [
            line.strip()
            for line in selection_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if len(selected_ids) != len(set(selected_ids)):
            raise ValueError("Selection contains duplicate article IDs")
        articles_by_id = {
            article.id: article
            for article in _select_articles(db, event_linked_only, None)
        }
        missing_ids = [
            article_id
            for article_id in selected_ids
            if article_id not in articles_by_id
        ]
        if missing_ids:
            raise ValueError(
                "Selection contains unknown or out-of-scope article IDs: "
                + ", ".join(missing_ids[:10])
            )
        articles = [articles_by_id[article_id] for article_id in selected_ids]
    else:
        articles = _select_articles(db, event_linked_only, None)
    existing_records = db.get_many(
        ArticleQualityRecord,
        filters={"dataset_version": dataset_version},
    )
    records = {record.article_id: record for record in existing_records}
    for article in articles:
        if article.id not in records:
            records[article.id] = service.ensure_article_record(article)
    if not force:
        articles = [
            article
            for article in articles
            if not records[article.id].cleaner_model
        ]
    eligible_articles: List[Article] = []
    skipped = 0
    for article in articles:
        record = records[article.id]
        if not service.article_is_eligible_for_cleanup(record):
            skipped += 1
            continue
        eligible_articles.append(article)
    articles = eligible_articles
    articles = articles[:limit]
    if skipped:
        console.print(
            f"Skipped {skipped} snapshots blocked by deterministic quality gates."
        )
    if not articles:
        console.print("No articles require cleanup for this selection.")
        return 0
    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(concurrency)
    failure_details: List[Dict[str, str]] = []

    async def clean_one(index: int, article: Article) -> bool:
        async with semaphore:
            try:
                await service.clean_article(article)
                console.print(f"[{index}/{len(articles)}] cleaned {article.id}")
                return True
            except Exception as error:
                if (
                    isinstance(error, RuntimeError)
                    and "returned no usable content" in str(error)
                ):
                    service.record_terminal_cleanup_failure(article, error)
                failure_details.append(
                    {
                        "article_id": article.id,
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                )
                console.print(
                    f"[{index}/{len(articles)}] [red]failed[/red] {article.id}: "
                    f"{type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(clean_one(index, article) for index, article in enumerate(articles, 1))
    )
    failures = results.count(False)
    usage = raw_llm.get_usage_report()
    elapsed = time.perf_counter() - started
    report = {
        "artifact": "article-cleanup-run-report",
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": round(elapsed, 3),
        "dataset_version": dataset_version,
        "model": llm.model_name,
        "cleaner_prompt_version": CLEANER_PROMPT_VERSION,
        "concurrency": concurrency,
        "execution_mode": "bounded_async",
        "selected_articles": len(articles),
        "succeeded_articles": results.count(True),
        "failed_articles": failures,
        "failure_details": failure_details,
        "throughput_articles_per_minute": round(
            len(articles) * 60 / max(elapsed, 0.001),
            3,
        ),
        "usage": usage,
    }
    if usage_report:
        usage_report.parent.mkdir(parents=True, exist_ok=True)
        usage_report.write_text(
            json.dumps(report, indent=2) + "\n",
            encoding="utf-8",
        )
        console.print(f"Usage report: {usage_report}")
    console.print(
        "Usage: "
        f"{usage['prompt_tokens']:,} prompt + "
        f"{usage['completion_tokens']:,} completion tokens; "
        f"estimated ${usage['estimated_cost_usd']:.6f}; "
        f"{usage['calls']} calls; {report['wall_seconds']:.1f}s wall time"
    )
    if failures:
        console.print(f"[yellow]Cleanup completed with {failures} failure(s).[/yellow]")
    return failures


async def _validate_events(
    db_path: Path,
    dataset_version: str,
    extractor_model: Optional[str],
    verifier_model: str,
    event_id: Optional[str],
    selection_file: Optional[Path],
    all_sources: bool,
    allow_orphan_recovery_candidates: bool,
    limit: int,
    sampling: str,
    sample_seed: int,
    concurrency: int,
    usage_report: Optional[Path],
    force: bool,
) -> int:
    db = GenericDatabase(str(db_path))
    base_config = get_config().llm
    extractor_config = base_config.model_copy(
        update={"model": extractor_model or base_config.model}
    )
    verifier_config = base_config.model_copy(update={"model": verifier_model})
    raw_extractor_llm = LiteLLMClient(extractor_config)
    raw_verifier_llm = LiteLLMClient(verifier_config)
    extractor_llm = LiteLLMStructuredClient(raw_extractor_llm)
    verifier_llm = LiteLLMStructuredClient(raw_verifier_llm)
    service = EvidenceQualityService(
        db,
        dataset_version,
        extractor=EventEvidenceExtractor(extractor_llm),
        verifier=EventEvidenceVerifier(verifier_llm),
    )

    pairs = _select_event_article_pairs(
        db,
        event_id=event_id,
        selection_file=selection_file,
        all_sources=all_sources,
        allow_orphan_recovery_candidates=allow_orphan_recovery_candidates,
    )
    existing_pairs = _current_validation_pairs(
        db.get_many(EventEvidenceVerification),
        dataset_version,
    )
    requested_pairs = len(pairs)
    already_validated_pairs = sum(
        (event.id, article.id) in existing_pairs for event, article in pairs
    )
    if not force:
        pairs = [
            pair for pair in pairs if (pair[0].id, pair[1].id) not in existing_pairs
        ]

    skipped_details: List[Dict[str, str]] = []
    eligible_pairs = []
    for event, article in pairs:
        record = service.ensure_article_record(article)
        if not service.article_is_eligible_for_llm(record):
            skipped_details.append(
                {
                    "event_id": event.id,
                    "article_id": article.id,
                    "reason": "deterministic_article_gate",
                }
            )
            continue
        eligible_pairs.append((event, article))
    pairs = _sample_validation_pairs(
        eligible_pairs,
        limit=limit,
        sampling=sampling,
        seed=sample_seed,
    )
    if skipped_details:
        console.print(
            f"Skipped {len(skipped_details)} pairs blocked by deterministic gates."
        )
    if not pairs:
        console.print("No event-source pairs require validation for this selection.")
        return 0

    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(concurrency)
    failure_details: List[Dict[str, str]] = []
    action_counts: Dict[str, int] = {}

    async def validate_one(index: int, event: Event, article: Article) -> bool:
        async with semaphore:
            try:
                _, verification = await service.validate_event(event, article)
                action = verification.action.value
                action_counts[action] = action_counts.get(action, 0) + 1
                console.print(
                    f"[{index}/{len(pairs)}] {event.id}::{article.id}: {action}"
                )
                return True
            except Exception as error:
                failure_details.append(
                    {
                        "event_id": event.id,
                        "article_id": article.id,
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                )
                console.print(
                    f"[{index}/{len(pairs)}] [red]failed[/red] "
                    f"{event.id}::{article.id}: {type(error).__name__}: {error}"
                )
                return False

    results = await asyncio.gather(
        *(
            validate_one(index, event, article)
            for index, (event, article) in enumerate(pairs, 1)
        )
    )
    failures = results.count(False)
    extractor_usage = raw_extractor_llm.get_usage_report()
    verifier_usage = raw_verifier_llm.get_usage_report()
    elapsed = time.perf_counter() - started
    report = {
        "artifact": "event-validation-run-report",
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": round(elapsed, 3),
        "dataset_version": dataset_version,
        "extractor_model": extractor_llm.model_name,
        "verifier_model": verifier_llm.model_name,
        "extractor_prompt_version": EXTRACTOR_PROMPT_VERSION,
        "verifier_prompt_version": VERIFIER_PROMPT_VERSION,
        "sampling": sampling,
        "sample_seed": sample_seed,
        "concurrency": concurrency,
        "execution_mode": "bounded_async",
        "requested_pairs": requested_pairs,
        "already_validated_pairs": already_validated_pairs,
        "selected_pairs": len(pairs),
        "succeeded_pairs": results.count(True),
        "failed_pairs": failures,
        "skipped_pairs": len(skipped_details),
        "action_counts": action_counts,
        "failure_details": failure_details,
        "skipped_details": skipped_details,
        "extractor_usage": extractor_usage,
        "verifier_usage": verifier_usage,
        "estimated_cost_usd": round(
            extractor_usage["estimated_cost_usd"]
            + verifier_usage["estimated_cost_usd"],
            6,
        ),
    }
    if usage_report:
        usage_report.parent.mkdir(parents=True, exist_ok=True)
        usage_report.write_text(
            json.dumps(report, indent=2) + "\n",
            encoding="utf-8",
        )
        console.print(f"Usage report: {usage_report}")
    console.print(
        "Usage: "
        f"{extractor_usage['prompt_tokens'] + verifier_usage['prompt_tokens']:,} "
        "prompt + "
        f"{extractor_usage['completion_tokens'] + verifier_usage['completion_tokens']:,} "
        f"completion tokens; estimated ${report['estimated_cost_usd']:.6f}; "
        f"{report['wall_seconds']:.1f}s wall time"
    )
    if failures:
        console.print(
            f"[yellow]Validation completed with {failures} failure(s).[/yellow]"
        )
    return failures


def _current_validation_pairs(
    records: List[EventEvidenceVerification],
    dataset_version: str,
) -> Set[Tuple[str, str]]:
    """Return pairs decided by the current verifier or traceability gate."""
    current_prompt_versions = {
        VERIFIER_PROMPT_VERSION,
        TRACEABILITY_VERSION,
        TERMINAL_VALIDATION_VERSION,
        REVISION_ADJUDICATOR_VERSION,
    }
    return {
        (record.event_id, record.article_id)
        for record in records
        if record.dataset_version == dataset_version
        and record.prompt_version in current_prompt_versions
    }


def _sample_validation_pairs(
    pairs: List[Tuple[Event, Article]],
    limit: int,
    sampling: str,
    seed: int,
) -> List[Tuple[Event, Article]]:
    """Select validation pairs reproducibly, balancing domains and questions."""
    if sampling == "sequential":
        return pairs[:limit]
    if sampling != "question-stratified":
        raise ValueError(
            "Unknown sampling mode "
            f"{sampling!r}; expected 'sequential' or 'question-stratified'"
        )

    rng = random.Random(seed)
    grouped: Dict[str, Dict[str, List[Tuple[Event, Article]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for event, article in pairs:
        domain = (
            event.domain.value
            if hasattr(event.domain, "value")
            else str(event.domain)
        )
        question = event.extracted_for_question_id or event.id
        grouped[domain][question].append((event, article))

    domain_queues: Dict[str, Deque[Deque[Tuple[Event, Article]]]] = {}
    for domain, question_groups in grouped.items():
        queues: List[Deque[Tuple[Event, Article]]] = []
        for group_pairs in question_groups.values():
            rng.shuffle(group_pairs)
            queues.append(deque(group_pairs))
        rng.shuffle(queues)
        domain_queues[domain] = deque(queues)

    domains = sorted(domain_queues)
    rng.shuffle(domains)
    selected: List[Tuple[Event, Article]] = []
    target = min(limit, len(pairs))
    while len(selected) < target:
        added = False
        for domain in domains:
            groups = domain_queues[domain]
            if not groups or len(selected) >= target:
                continue
            group = groups.popleft()
            selected.append(group.popleft())
            if group:
                groups.append(group)
            added = True
        if not added:
            break
    return selected


def _select_event_article_pairs(
    db: GenericDatabase,
    event_id: Optional[str],
    selection_file: Optional[Path],
    all_sources: bool,
    allow_orphan_recovery_candidates: bool = False,
) -> List[tuple[Event, Article]]:
    if event_id and selection_file:
        raise ValueError("Use either --event or --selection-file, not both")

    if selection_file:
        pair_ids = [
            line.strip()
            for line in selection_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if len(pair_ids) != len(set(pair_ids)):
            raise ValueError("Selection contains duplicate event-source pairs")
        pairs = []
        for pair_id in pair_ids:
            if "::" not in pair_id:
                raise ValueError(
                    f"Invalid pair {pair_id!r}; expected event_id::article_id"
                )
            selected_event_id, article_id = pair_id.split("::", 1)
            event = db.get(Event, selected_event_id)
            article = db.get(Article, article_id)
            if event is None or article is None:
                raise ValueError(f"Unknown event-source pair: {pair_id}")
            is_cited = article_id in set(_event_article_ids(event))
            recovery_events = article.metadata.get(
                "orphan_recovery_for_event_ids", []
            )
            is_scoped_recovery = (
                allow_orphan_recovery_candidates
                and selected_event_id in recovery_events
            )
            if not is_cited and not is_scoped_recovery:
                raise ValueError(f"Article is not cited by event: {pair_id}")
            pairs.append((event, article))
        return pairs

    events = [db.get(Event, event_id)] if event_id else db.get_many(Event)
    pairs = []
    for event in events:
        if event is None or event.is_outcome:
            continue
        articles = [
            article
            for article_id in _event_article_ids(event)
            if (article := db.get(Article, article_id)) is not None
        ]
        if all_sources:
            pairs.extend((event, article) for article in articles)
        elif articles:
            pairs.append((event, articles[0]))
    return pairs


def _event_article_ids(event: Event) -> List[str]:
    seen: Set[str] = set()
    article_ids = []
    for article_id in [event.source_article_id, *event.article_ids]:
        if article_id and article_id not in seen:
            seen.add(article_id)
            article_ids.append(article_id)
    return article_ids


def _select_articles(
    db: GenericDatabase,
    event_linked_only: bool,
    limit: Optional[int],
) -> List[Article]:
    article_ids: Optional[Set[str]] = None
    if event_linked_only:
        article_ids = set()
        for event in db.get_many(Event):
            if event.source_article_id:
                article_ids.add(event.source_article_id)
            article_ids.update(event.article_ids)

    articles = db.get_many(Article)
    if article_ids is not None:
        articles = [article for article in articles if article.id in article_ids]
    articles.sort(key=lambda article: article.id)
    return articles[:limit] if limit is not None else articles
