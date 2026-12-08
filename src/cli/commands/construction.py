"""Commands for the versioned benchmark-construction workflow."""

import asyncio
import json
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console

from src.config.pipeline import SATISFACTION_DEFAULTS, EvidenceSatisfactionConfig
from src.domain.models import Question
from src.pipelines.construction.orchestrator import ConstructionPipeline
from src.pipelines.construction.sdk_runtime import AgentsSDKRuntime

app = typer.Typer(no_args_is_help=True)
console = Console()


def _configure_utf8_streams() -> None:
    """Prevent Unicode crawler logs from aborting collection on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


@app.command("run")
def run_construction(
    topic: str = typer.Option(
        ...,
        "--topic",
        help="Resolved event topic used to generate the question.",
    ),
    db_path: Path = typer.Option(
        ...,
        "--db",
        help="Path to a new SQLite database for this construction run.",
    ),
    model: str = typer.Option(
        "gemini/gemini-3.1-pro-preview",
        "--model",
        help="LiteLLM model identifier used by all bounded specialists.",
    ),
    dataset_version: str = typer.Option("v2-live", "--dataset-version"),
    max_search_results: int = typer.Option(5, min=1, max=10),
    max_search_queries: int = typer.Option(3, min=1, max=6),
    provider_timeout_seconds: int = typer.Option(480, min=30, max=1800),
    min_approved_articles: int = typer.Option(
        SATISFACTION_DEFAULTS.min_articles,
        "--min-approved-articles",
        min=1,
        help="Minimum cleaned, approved articles required before synthesis.",
    ),
    blocking_semantic_requirement: List[str] = typer.Option(
        list(SATISFACTION_DEFAULTS.blocking_semantic_requirements),
        "--blocking-semantic-requirement",
        help=(
            "Semantic coverage requirement that blocks a run; repeat to build "
            "the set. Choices: outcome_resolution, timeline, key_developments, "
            "citations, counterevidence, assessor_notes. Narrowing this lowers "
            "the evidence bar and must be recorded in the dataset notes."
        ),
    ),
    require_coverage_ready: bool = typer.Option(
        SATISFACTION_DEFAULTS.require_coverage_ready,
        "--require-coverage-ready/--no-require-coverage-ready",
        help="Also require the coverage assessor's own ready flag.",
    ),
    min_graph_events: int = typer.Option(
        SATISFACTION_DEFAULTS.min_graph_events,
        "--min-graph-events",
        min=2,
    ),
    min_graph_depth: int = typer.Option(
        SATISFACTION_DEFAULTS.min_graph_depth,
        "--min-graph-depth",
        min=1,
    ),
    review_claims: bool = typer.Option(False, "--review-claims", help="Review event claims before graph construction."),
    cleaner_concurrency: int = typer.Option(3, min=1, max=8),
    relevance_concurrency: int = typer.Option(
        3,
        min=1,
        max=8,
        help="Maximum concurrent question-specific article relevance checks.",
    ),
    max_evidence_rounds: int = typer.Option(
        3,
        "--max-evidence-rounds",
        min=1,
        max=10,
        help="Bounded collect-clean-reassess rounds before evidence failure.",
    ),
    allow_model_content: bool = typer.Option(
        False,
        "--allow-model-content",
        help="Acknowledge that fetched article snapshots are sent to the model.",
    ),
    source_url: List[str] = typer.Option(
        [],
        "--source-url",
        help="Repeatable live source URL used for seeding and evidence recovery.",
    ),
) -> None:
    """Build one question, evidence dossier, explanation, and graph end to end."""
    _configure_utf8_streams()
    if db_path.exists() and db_path.stat().st_size > 0:
        raise typer.BadParameter(
            f"Refusing to use non-empty database: {db_path}. Choose a new path."
        )
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content to permit article cleanup and synthesis."
        )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    runtime = AgentsSDKRuntime(
        model_id=model,
        provider_call_timeout_seconds=provider_timeout_seconds,
    )
    pipeline = ConstructionPipeline(
        db_path=db_path,
        runtime=runtime,
        dataset_version=dataset_version,
        max_search_results=max_search_results,
        max_search_queries_per_round=max_search_queries,
        requirements=EvidenceSatisfactionConfig(
            min_articles=min_approved_articles,
            min_graph_events=min_graph_events,
            min_graph_depth=min_graph_depth,
            blocking_semantic_requirements=tuple(blocking_semantic_requirement),
            require_coverage_ready=require_coverage_ready,
        ),
        cleaner_concurrency=cleaner_concurrency,
        relevance_concurrency=relevance_concurrency,
        max_evidence_rounds=max_evidence_rounds,
        source_urls=source_url,
    )
    result = asyncio.run(pipeline.run(topic))
    console.print(json.dumps(result.model_dump(), indent=2))


@app.command("resume-graph")
def resume_graph(
    db_path: Path = typer.Option(..., "--db", help="Existing construction database."),
    run_id: str = typer.Option(..., "--run-id"),
    model: str = typer.Option(
        "gemini/gemini-3.1-pro-preview", "--model"
    ),
) -> None:
    """Resume graph construction from a validated dossier and explanation."""
    _configure_utf8_streams()
    if not db_path.exists():
        raise typer.BadParameter(f"Database does not exist: {db_path}")
    runtime = AgentsSDKRuntime(model_id=model)
    pipeline = ConstructionPipeline(db_path=db_path, runtime=runtime)
    result = asyncio.run(pipeline.resume_graph(run_id))
    console.print(json.dumps(result.model_dump(), indent=2))


@app.command("questions")
def construct_existing_questions(
    question_ids: Optional[List[str]] = typer.Option(
        None,
        "--question",
        "-q",
        help="Existing resolved question ID; repeat for a batch.",
    ),
    all_resolved: bool = typer.Option(
        False,
        "--all-resolved",
        help="Process every resolved question not marked to skip evidence.",
    ),
    db_path: Path = typer.Option(
        ...,
        "--db",
        help="Existing benchmark database.",
    ),
    model: str = typer.Option(
        "gemini/gemini-3.1-pro-preview",
        "--model",
    ),
    dataset_version: str = typer.Option("v2-live", "--dataset-version"),
    max_search_results: int = typer.Option(5, min=1, max=10),
    max_search_queries: int = typer.Option(3, min=1, max=6),
    provider_timeout_seconds: int = typer.Option(480, min=30, max=1800),
    min_approved_articles: int = typer.Option(
        SATISFACTION_DEFAULTS.min_articles,
        "--min-approved-articles",
        min=1,
    ),
    blocking_semantic_requirement: List[str] = typer.Option(
        list(SATISFACTION_DEFAULTS.blocking_semantic_requirements),
        "--blocking-semantic-requirement",
        help=(
            "Semantic coverage requirement that blocks a run; repeat to build "
            "the set. Choices: outcome_resolution, timeline, key_developments, "
            "citations, counterevidence, assessor_notes. Narrowing this lowers "
            "the evidence bar and must be recorded in the dataset notes."
        ),
    ),
    require_coverage_ready: bool = typer.Option(
        SATISFACTION_DEFAULTS.require_coverage_ready,
        "--require-coverage-ready/--no-require-coverage-ready",
        help="Also require the coverage assessor's own ready flag.",
    ),
    min_graph_events: int = typer.Option(
        SATISFACTION_DEFAULTS.min_graph_events,
        "--min-graph-events",
        min=2,
    ),
    min_graph_depth: int = typer.Option(
        SATISFACTION_DEFAULTS.min_graph_depth,
        "--min-graph-depth",
        min=1,
    ),
    cleaner_concurrency: int = typer.Option(3, min=1, max=8),
    relevance_concurrency: int = typer.Option(
        3,
        min=1,
        max=8,
        help="Maximum concurrent question-specific article relevance checks.",
    ),
    max_evidence_rounds: int = typer.Option(3, min=1, max=10),
    source_url: List[str] = typer.Option(
        [],
        "--source-url",
        help=(
            "Repeatable trusted source URL used to seed evidence collection "
            "for the selected question or questions."
        ),
    ),
    review_claims: bool = typer.Option(False, "--review-claims", help="Review event claims before graph construction."),
    rebuild_existing: bool = typer.Option(
        False,
        "--rebuild-existing",
        help=(
            "Create a new evidence dossier and graph revision even when the "
            "question already has a committed graph."
        ),
    ),
    allow_model_content: bool = typer.Option(
        False,
        "--allow-model-content",
        help="Acknowledge that fetched snapshots are sent to the model.",
    ),
) -> None:
    """Build evidence, explanation, and graphs for resolved DB questions."""
    _configure_utf8_streams()
    if not db_path.exists():
        raise typer.BadParameter(f"Database does not exist: {db_path}")
    if not allow_model_content:
        raise typer.BadParameter(
            "Pass --allow-model-content to permit article cleanup and synthesis."
        )
    if all_resolved and question_ids:
        raise typer.BadParameter(
            "Use either --all-resolved or one or more --question values."
        )
    if not all_resolved and not question_ids:
        raise typer.BadParameter(
            "Provide --all-resolved or at least one --question value."
        )
    runtime = AgentsSDKRuntime(
        model_id=model,
        provider_call_timeout_seconds=provider_timeout_seconds,
    )
    pipeline = ConstructionPipeline(
        db_path=db_path,
        runtime=runtime,
        dataset_version=dataset_version,
        max_search_results=max_search_results,
        max_search_queries_per_round=max_search_queries,
        requirements=EvidenceSatisfactionConfig(
            min_articles=min_approved_articles,
            min_graph_events=min_graph_events,
            min_graph_depth=min_graph_depth,
            blocking_semantic_requirements=tuple(blocking_semantic_requirement),
            require_coverage_ready=require_coverage_ready,
        ),
        cleaner_concurrency=cleaner_concurrency,
        relevance_concurrency=relevance_concurrency,
        max_evidence_rounds=max_evidence_rounds,
        source_urls=source_url,
        review_claims=review_claims,
    )
    pipeline.review_claims = review_claims
    selected_ids = list(question_ids or [])
    if all_resolved:
        selected_ids = sorted(
            question.id
            for question in pipeline.db.get_many(Question)
            if question.ground_truth is not None and not question.skip_evidence
        )
    result = asyncio.run(
        pipeline.run_questions(
            selected_ids,
            rebuild_existing=rebuild_existing,
        )
    )
    console.print(json.dumps(result.model_dump(), indent=2))
