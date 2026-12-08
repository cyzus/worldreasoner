"""Tests for conservative publication-date extraction."""

from datetime import datetime, timezone

from src.services.publication_date_service import (
    extract_observed_publication_date,
)


def test_extracts_structured_publication_metadata() -> None:
    observed = extract_observed_publication_date(
        "Substantive article content without a visible byline date.",
        {"article:published_time": "2026-01-12T14:30:00Z"},
    )

    assert observed is not None
    assert observed.value == datetime(2026, 1, 12, 14, 30, tzinfo=timezone.utc)
    assert observed.provenance == "page_metadata"


def test_extracts_labeled_visible_publication_date() -> None:
    observed = extract_observed_publication_date(
        "Published\nJan. 13, 2026 7:45am EST\n\nArticle body.",
    )

    assert observed is not None
    assert observed.value == datetime(2026, 1, 13, tzinfo=timezone.utc)
    assert observed.provenance == "content_labeled_date"


def test_ignores_unlabeled_event_and_approval_dates() -> None:
    observed = extract_observed_publication_date(
        "Approval date: January 12, 2026. The meeting occurred January 10, 2026.",
    )

    assert observed is None


def test_inline_author_date_is_calendar_day_only():
    result = extract_observed_publication_date('By Daniel Kramer | September 25, 2025')
    assert result.value.date().isoformat() == '2025-09-25'
    assert result.provenance == 'content_publication_header'


def test_headline_category_timestamp_before_body():
    result = extract_observed_publication_date('# Headline\n\n[Economy](https://example.com/economy)\n\nMay 13, 2025 3:24 PM EDT\n\nArticle body')
    assert result.value.date().isoformat() == '2025-05-13'


def test_date_after_article_prose_is_not_header():
    assert extract_observed_publication_date('# Headline\nThe meeting occurred:\nMay 13, 2025 3:24 PM EDT') is None


def test_conflicting_inline_headers_are_not_resolved_arbitrarily():
    assert extract_observed_publication_date('By A Writer | May 13, 2025\nBy B Writer | May 14, 2025') is None
