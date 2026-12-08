from src.services.evidence_quality.publisher_metadata import publication_metadata


def test_matching_article_published_not_modified():
    html = '<meta property="og:title" content="Museum Opens"><meta property="article:published_time" content="2025-01-01T09:00:00Z"><meta property="article:modified_time" content="2026-02-02">'
    result = publication_metadata(html, "Museum opens")
    assert result["status"] == "observed_publication_metadata"
    assert [r["day"] for r in result["observations"]] == ["2025-01-01"]


def test_other_page_is_not_evidence():
    html = '<meta property="og:title" content="Subscription required"><meta property="article:published_time" content="2025-01-01">'
    assert publication_metadata(html, "Museum opens")["status"] == "identity_mismatch"


def test_jsonld_only_matching_article_not_related_article():
    html = '''<script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","headline":"Museum opens","datePublished":"2025-01-01"},{"@type":"NewsArticle","headline":"Related story","datePublished":"2026-02-02"}]}</script>'''
    result = publication_metadata(html, "Museum opens")
    assert result["status"] == "observed_publication_metadata"
    assert len(result["observations"]) == 1


def test_conflicting_publication_fields_do_not_pass():
    html = '<meta property="og:title" content="Museum opens"><meta property="article:published_time" content="2025-01-01"><meta name="datePublished" content="2026-02-02">'
    assert publication_metadata(html, "Museum opens")["status"] == "conflicting_publication_metadata"


def test_advertised_publisher_suffix_is_not_a_different_headline():
    html = '<meta property="og:title" content="Museum opens"><meta property="og:site_name" content="Daily News"><meta property="article:published_time" content="2025-01-01">'
    assert publication_metadata(html, "Museum opens - Daily News")["status"] == "observed_publication_metadata"
    assert publication_metadata(html, "Museum opens - New wing planned")["status"] == "identity_mismatch"


def test_malformed_external_schema_does_not_abort_the_audit():
    html = '<script type="application/ld+json">{"@type":[{}],"headline":"Museum opens","datePublished":"2025-01-01"}</script>'
    assert publication_metadata(html, 'Museum opens')['status'] == 'identity_mismatch'
