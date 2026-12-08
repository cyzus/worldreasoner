"""Tests for policy-versioned KER eligibility filtering."""

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.benchmark.evaluate_reasoning_graphs import (
    ALL_ELIGIBILITY_POLICIES,
    EventNode,
    ImpactScores,
    drop_post_resolution_articles,
    greedy_event_matches,
    is_finalized_snapshot,
    key_event_metrics,
    load_frozen_eligibility,
    load_ker_eligible_event_ids,
)


def _event(event_id: str) -> EventNode:
    return EventNode(
        id=event_id,
        question_id="question-1",
        title=f"Event {event_id}",
        description="A detailed event description.",
        occurred_date=None,
        article_ids=(),
    )


def test_key_event_metrics_excludes_ineligible_reference_events() -> None:
    events = [_event("eligible"), _event("excluded")]
    metrics = key_event_metrics(
        hindsight_events=events,
        forecast_events=[_event("forecast")],
        matched_h={0, 1},
        matched_f={0},
        impact_scores=ImpactScores(
            key_scores={"eligible": 0.8, "excluded": 0.9},
            primary_signed_scores={},
        ),
        key_event_top_k=5,
        key_event_min_score=0.2,
        eligible_event_ids={"eligible"},
    )

    assert metrics["key_events"] == 1
    assert metrics["matched_key_events"] == 1
    assert metrics["key_event_recall"] == 1.0


def test_temporal_gate_rejects_text_match_with_missing_date() -> None:
    matches = greedy_event_matches(
        hindsight=[_event("hindsight")],
        forecast=[_event("forecast")],
        threshold=0.0,
        method="token",
        date_window_days=7,
    )

    assert matches == []


def test_load_ker_eligible_event_ids_uses_latest_policy_decision() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        create table event_metric_eligibility (
            event_id text,
            dataset_version text,
            metric text,
            status text,
            policy_version text,
            created_at text
        )
        """
    )
    conn.executemany(
        "insert into event_metric_eligibility values (?, ?, ?, ?, ?, ?)",
        [
            ("event-1", "v2.0", "ker", "excluded_unverifiable", "policy-1", "1"),
            ("event-1", "v2.0", "ker", "eligible", "policy-1", "2"),
            ("event-2", "v2.0", "ker", "eligible_repaired", "policy-1", "1"),
            ("event-3", "v2.0", "ker", "eligible", "other-policy", "1"),
        ],
    )

    eligible = load_ker_eligible_event_ids(conn, "v2.0", "policy-1")

    assert eligible == {"event-1", "event-2"}


def _authority_table() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        create table event_metric_eligibility (
            event_id text, dataset_version text, metric text, status text,
            policy_version text, decided_by text, created_at text, updated_at text
        )
        """
    )
    return conn


def test_load_ker_eligible_event_ids_prefers_authority_over_recency() -> None:
    conn = _authority_table()
    conn.executemany(
        "insert into event_metric_eligibility values (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            # A researcher verdict outranks a later automatic re-run.
            ("event-1", "v2.0", "ker", "eligible", "policy-1", "researcher_yc", "1", "1"),
            ("event-1", "v2.0", "ker", "excluded_unverifiable", "policy-1", "policy", "9", "9"),
            # An in-place UPDATE keeps an old created_at; updated_at must win.
            ("event-2", "v2.0", "ker", "excluded_unverifiable", "policy-1", "policy", "5", "5"),
            ("event-2", "v2.0", "ker", "eligible", "policy-1", "policy", "1", "7"),
        ],
    )

    assert load_ker_eligible_event_ids(conn, "v2.0", "policy-1") == {"event-1", "event-2"}


def test_load_ker_eligible_event_ids_any_policy_keeps_later_passes() -> None:
    conn = _authority_table()
    conn.executemany(
        "insert into event_metric_eligibility values (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("event-1", "v2.0", "ker", "eligible", "policy-1", "policy", "1", "1"),
            ("event-2", "v2.0", "ker", "eligible_repaired", "readjudication-v1", "policy", "1", "2"),
        ],
    )

    assert load_ker_eligible_event_ids(conn, "v2.0", "policy-1") == {"event-1"}
    assert load_ker_eligible_event_ids(
        conn, "v2.0", ALL_ELIGIBILITY_POLICIES
    ) == {"event-1", "event-2"}


def _write_freeze(tmp_path: Path, items: list[dict]) -> Path:
    path = tmp_path / "eligibility.json"
    path.write_text(json.dumps({"artifact": "eligibility", "items": items}), encoding="utf-8")
    return path


def _item(event_id: str, status: str, is_key: bool, rank: int | None, **extra) -> dict:
    return {
        "event_id": event_id,
        "question_id": "question-1",
        "metric": "ker",
        "status": status,
        "is_key_event": is_key,
        "key_event_rank": rank,
        "key_event_score": 0.5,
        "evidence_article_ids": extra.get("evidence", []),
    }


def test_load_frozen_eligibility_orders_usable_key_events_by_rank(tmp_path: Path) -> None:
    path = _write_freeze(
        tmp_path,
        [
            _item("k2", "eligible", True, 2, evidence=["a2"]),
            _item("k1", "eligible_repaired", True, 1, evidence=["a1"]),
            _item("k-excluded", "excluded_post_resolution", True, 3, evidence=["a3"]),
            _item("plain", "eligible", False, None, evidence=["a4"]),
        ],
    )

    frozen = load_frozen_eligibility(path)

    assert frozen.usable_event_ids == {"k1", "k2", "plain"}
    assert frozen.key_event_order == {"question-1": ["k1", "k2"]}
    assert frozen.evidence_article_ids == {"question-1": {"a1", "a2", "a4"}}


def test_key_event_metrics_uses_frozen_selection_over_impact_scores() -> None:
    events = [_event("selected"), _event("high-impact"), _event("selected-2")]
    metrics = key_event_metrics(
        hindsight_events=events,
        forecast_events=[_event("forecast")],
        matched_h={0},
        matched_f={0},
        impact_scores=ImpactScores(
            key_scores={"high-impact": 0.99}, primary_signed_scores={}
        ),
        key_event_top_k=5,
        key_event_min_score=0.2,
        eligible_event_ids={"selected", "high-impact", "selected-2"},
        key_event_order=["selected", "selected-2", "not-in-graph"],
    )

    assert metrics["key_events"] == 2
    assert metrics["matched_key_events"] == 1
    assert metrics["key_event_recall"] == 0.5


def test_is_finalized_snapshot_detects_freeze_manifest(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps({"snapshot_finalized": True}), encoding="utf-8"
    )

    assert is_finalized_snapshot(tmp_path / "worldreasoner.db")
    assert not is_finalized_snapshot(tmp_path / "sub" / "worldreasoner.db")


def test_drop_post_resolution_articles_keeps_resolution_day_and_undated() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("create table questions (id text, resolution_date text)")
    conn.execute("create table articles (id text, published_date text)")
    conn.execute("insert into questions values ('q', '2025-06-30T00:00:00+00:00')")
    conn.executemany(
        "insert into articles values (?, ?)",
        [
            ("before", "2025-06-01T12:00:00+00:00"),
            ("same-day", "2025-06-30T18:00:00+00:00"),
            ("after", "2025-07-01T00:00:00+00:00"),
            ("undated", None),
        ],
    )

    kept = drop_post_resolution_articles(
        conn, {"q": {"before", "same-day", "after", "undated"}}
    )

    assert kept == {"q": {"before", "same-day", "undated"}}


def test_load_ker_eligible_event_ids_requires_materialized_policy() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row

    with pytest.raises(ValueError, match="event_metric_eligibility is absent"):
        load_ker_eligible_event_ids(conn, "v2.0", "policy-1")
