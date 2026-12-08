"""Cover the publisher-metadata recovery that unblocks the publication anchor."""

from datetime import datetime, timezone
from types import SimpleNamespace

from src.services.evidence_quality.publication_anchor import article_anchor_is_verified
from scripts.analysis.backfill_publication_metadata import (
    classify_leakage,
    page_publication_date,
)

# A body with no labeled publication header, which is the shape ~95% of stored
# articles have once the markdown conversion has dropped the page metadata.
BODY = "# Headline\n\nA paragraph of article text that names no publication date.\n"


def article(published_day, metadata=None):
    return SimpleNamespace(
        id="art_test_1",
        content=BODY,
        published_date=datetime.fromisoformat(published_day).replace(tzinfo=timezone.utc),
        metadata=metadata or {},
    )


def backfilled(published_day, declared):
    return article(published_day, {
        "fetch_metadata": {"article:published_time": declared},
        "publication_date_provenance": "page_metadata",
        "publication_metadata_policy": "publication-metadata-backfill-v1",
    })


def test_meta_tag_is_preferred_over_json_ld():
    html = (
        '<html><head>'
        '<meta property="article:published_time" content="2025-03-04T09:00:00Z">'
        '<script type="application/ld+json">{"datePublished": "2019-01-01"}</script>'
        '</head></html>'
    )
    assert page_publication_date(html) == (
        "article:published_time", "2025-03-04T09:00:00Z")


def test_json_ld_is_read_when_no_meta_tag_declares_the_date():
    html = (
        '<html><head><script type="application/ld+json">'
        '{"@type": "NewsArticle", "datePublished": "2025-03-04T09:00:00Z"}'
        '</script></head></html>'
    )
    assert page_publication_date(html) == (
        "ld+json.datePublished", "2025-03-04T09:00:00Z")


def test_page_without_a_declared_date_returns_nothing():
    assert page_publication_date("<html><head></head><body>text</body></html>") is None


def test_malformed_json_ld_does_not_abort_the_scan():
    html = (
        '<html><head>'
        '<script type="application/ld+json">{not json</script>'
        '<script type="application/ld+json">{"datePublished": "2025-03-04"}</script>'
        '</head></html>'
    )
    assert page_publication_date(html) == ("ld+json.datePublished", "2025-03-04")


def test_anchor_stays_unverified_without_the_backfill():
    """The pre-backfill state: a real stored date that nothing corroborates."""
    assert article_anchor_is_verified(article("2025-03-04")) is False


def test_backfill_verifies_the_anchor_when_the_publisher_agrees():
    assert article_anchor_is_verified(
        backfilled("2025-03-04", "2025-03-04T09:00:00Z")) is True


def test_backfill_alone_does_not_verify_a_date_the_publisher_contradicts():
    """Writing metadata is not enough for the ~27% whose stored date is wrong.

    The anchor compares the publisher's day against the stored day, so those
    articles stay unverified until --correct-dates replaces the stored value.
    """
    assert article_anchor_is_verified(
        backfilled("2025-06-15", "2025-11-26T13:43:58+00:00")) is False


def test_correcting_the_stored_date_verifies_the_anchor():
    assert article_anchor_is_verified(
        backfilled("2025-11-26", "2025-11-26T13:43:58+00:00")) is True


def test_an_explicit_verification_flag_still_overrides():
    stale = backfilled("2025-03-04", "2025-03-04T09:00:00Z")
    stale.metadata["publication_date_verified"] = False
    assert article_anchor_is_verified(stale) is False


WINDOWS = {"q1": ("2025-01-01", "2025-12-31")}


def record(day, question_id="q1", outcome="agrees"):
    return {"article_id": "a", "outcome": outcome, "publisher_day": day,
            "stored_day": day, "question_id": question_id}


def test_publication_after_resolution_leaks_into_every_slot():
    counts, leaks = classify_leakage([record("2026-04-20")], WINDOWS)
    assert counts["leaks_every_slot"] == 1
    assert leaks[0]["leak"] == "leaks_every_slot"


def test_publication_inside_the_window_leaks_only_into_early_slots():
    counts, _ = classify_leakage([record("2025-06-01")], WINDOWS)
    assert counts["leaks_early_slots"] == 1


def test_publication_before_the_window_opens_is_clean():
    counts, leaks = classify_leakage([record("2024-12-31")], WINDOWS)
    assert counts["within_window"] == 1
    assert leaks == []


def test_resolution_day_itself_counts_as_leakage():
    """Evidence dated the resolution day is not available to any forecast slot."""
    counts, _ = classify_leakage([record("2025-12-31")], WINDOWS)
    assert counts["leaks_every_slot"] == 1


def test_unfetched_articles_are_not_classified():
    counts, leaks = classify_leakage(
        [record("2026-04-20", outcome="http_403")], WINDOWS)
    assert counts == {} and leaks == []


def test_article_without_a_known_question_window_is_counted_apart():
    counts, leaks = classify_leakage([record("2026-04-20", question_id="q9")], WINDOWS)
    assert counts["no_question_window"] == 1
    assert leaks == []
