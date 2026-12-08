"""Publication metadata must have observable source provenance."""

from src.services.evidence_quality.publication_anchor import (
    POLICY, anchor_hold, audit_anchor, candidate_fingerprint,
)
from src.services.evidence_quality.publication_anchor import article_anchor_is_verified
from types import SimpleNamespace
from datetime import datetime
import hashlib
import json


def test_stored_article_default_is_not_independent_publication_provenance():
    article = SimpleNamespace(content="Body", published_date=datetime(2025, 1, 1), metadata={})
    assert not article_anchor_is_verified(article)
    for provenance in ("stored_article", "search_result", "archive_capture"):
        article.metadata = {"publication_date_provenance": provenance, "publication_date_verified": True}
        assert not article_anchor_is_verified(article)


def test_observable_metadata_and_explicit_false_are_respected():
    article = SimpleNamespace(content="Body", published_date=datetime(2025, 1, 1),
                              metadata={"publication_date_provenance": "page_metadata"})
    assert not article_anchor_is_verified(article)
    article.metadata['fetch_metadata'] = {'article:published_time': '2025-01-01'}
    assert article_anchor_is_verified(article)
    article.metadata['publication_date_verified'] = 'false'
    assert not article_anchor_is_verified(article)
    article.metadata['publication_date_verified'] = False
    assert not article_anchor_is_verified(article)


def test_contradictory_raw_header_overrides_metadata_verified_flag():
    article = SimpleNamespace(content="Published: January 1, 2026", published_date=datetime(2025, 1, 1),
                              metadata={"publication_date_provenance": "page_metadata", "publication_date_verified": True})
    assert not article_anchor_is_verified(article)


def test_explicit_negative_flag_is_not_cleared_by_a_matching_header():
    article = SimpleNamespace(content="Published: January 1, 2025", published_date=datetime(2025, 1, 1),
                              metadata={"publication_date_verified": False})
    assert not article_anchor_is_verified(article)


def test_bare_event_date_and_updated_date_are_not_publication_evidence():
    assert audit_anchor("Updated: January 1, 2025\nJanuary 1, 2025", "2025-01-01")["anchors"] == []


def test_labeled_header_corroborates_day_not_invented_time():
    result = audit_anchor("Published: January 1, 2025", "2025-01-01T15:00:00+00:00")
    assert result["status"] == "corroborated_by_raw_header"
    assert result["anchors"][0]["quote"] == "Published: January 1, 2025"


def test_byline_header_with_separator_is_supported():
    text = "# Headline\nBy [News Agency](https://example.com)\n|\nDec. 11, 2025"
    assert audit_anchor(text, "2025-12-11")["status"] == "corroborated_by_raw_header"


def test_body_date_after_byline_is_not_a_header():
    text = "By Reporter\nThe hearing was held.\nJanuary 1, 2025"
    assert audit_anchor(text, "2025-01-01")["anchors"] == []


def test_conflicts_remain_holds():
    assert audit_anchor("Published: January 1, 2026", "2024-01-01")["status"] == "stored_date_disagrees_with_header"
    assert audit_anchor("Published: January 1, 2025\nPublished: January 2, 2025", "2025-01-01")["status"] == "conflicting_publication_headers"


def test_one_day_offset_is_not_labeled_as_a_confirmed_error():
    result = audit_anchor("Published: May 29, 2025 at 11:27 PM ET", "2025-05-30")
    assert result["status"] == "adjacent_day_requires_timezone_review"


def test_empty_byline_does_not_establish_header_context():
    assert audit_anchor("By \nDecember 19, 2025", "2025-12-19")["anchors"] == []


def test_gate_requires_current_fingerprint_and_policy():
    row = {"candidate_id": "c", "event": {"date_basis": "relative_context"}, "articles": []}
    assert anchor_hold(row, None)
    audit = {"policy": POLICY, "fingerprint": candidate_fingerprint(row), "status": "publication_context_corroborated"}
    assert not anchor_hold(row, audit)
    row["articles"].append({"article_id": "new"})
    assert anchor_hold(row, audit)


def test_explicit_occurrence_does_not_need_publication_anchor():
    assert not anchor_hold({"event": {"date_basis": "explicit_occurrence"}}, None)


def test_json_wrapped_crawler_markdown_preserves_observable_publication_header():
    raw = json.dumps({'url': 'https://example.org/story',
                      'markdown': '# Story\nPublished: January 1, 2025\nArticle body.'})
    result = audit_anchor(raw, '2025-01-01')
    assert result['status'] == 'corroborated_by_raw_header'
    assert result['raw_sha256'] == hashlib.sha256(raw.encode()).hexdigest()


def test_wrapper_metadata_is_not_publication_evidence():
    raw = json.dumps({'published_date': '2025-01-01',
                      'markdown': '# Story\nUpdated: January 1, 2025\nBody.'})
    assert audit_anchor(raw, '2025-01-01')['anchors'] == []
