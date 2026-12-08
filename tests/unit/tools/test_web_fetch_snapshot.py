"""Unit tests for preservation-oriented web fetching."""

from unittest.mock import AsyncMock
import json

import pytest

from src.tools.collectors.web_fetch import WebFetchTool


def test_hydrated_article_preserves_body_and_date_without_related_content():
    article = {"type": "article", "title": "Official transaction",
               "date": "2024-07-06T23:32:37Z",
               "contentStructured": [{"html": "<p>" + "Transaction details. " * 40 + "</p>"}],
               "related": {"text": "Future outcome that must not be extracted"}}
    data = {"props": {"pageProps": {"pageObject": article}}}
    html = '<body><script id="__NEXT_DATA__" type="application/json">'
    html += json.dumps(data) + '</script></body>'
    title, content = WebFetchTool._extract_static_html(html)
    assert title == "Official transaction"
    assert "2024-07-06T23:32:37Z" in content
    assert "Transaction details." in content
    assert "Future outcome" not in content


def test_non_article_hydration_is_not_evidence():
    data = {"props": {"pageProps": {"pageObject": {
        "type": "navigation", "contentStructured": [{"text": "Menu " * 150}]}}}}
    html = '<body><script id="__NEXT_DATA__" type="application/json">'
    html += json.dumps(data) + '</script></body>'
    assert WebFetchTool._extract_static_html(html) is None


def test_short_hydrated_article_does_not_recurse_or_bypass_minimum_length():
    data = {"props": {"pageProps": {"pageObject": {
        "type": "article", "contentStructured": [{"text": "Too short"}]}}}}
    html = '<body><script id="__NEXT_DATA__" type="application/json">'
    html += json.dumps(data) + '</script></body>'
    assert WebFetchTool._extract_static_html(html) is None


def test_legacy_closed_br_does_not_discard_forecast_values() -> None:
    html = '<html><body><p>' + 'Background description. ' * 40 + '</p>'
    html += '<br><p>Forecast: 13-18 named storms and 5-9 hurricanes.</p></br>'
    html += '<p>Issued: 7 August 2025</p></body></html>'
    result = WebFetchTool._extract_static_html(html)
    assert result is not None
    assert '13-18 named storms and 5-9 hurricanes' in result[1]
    assert 'Issued: 7 August 2025' in result[1]


def test_inline_image_bytes_do_not_truncate_following_article_text() -> None:
    html = '<article><h1>Report</h1><p>' + 'Reported facts. ' * 60
    html += '</p><img alt="Chart" src="data:image/png;base64,' + 'A' * 60000
    html += '"><p>Final dated finding on July 24, 2025.</p></article>'
    result = WebFetchTool._extract_static_html(html)
    assert result is not None
    _, markdown = result
    assert len(markdown) < 2000
    assert 'Chart' in markdown
    assert 'Final dated finding on July 24, 2025.' in markdown
    assert 'base64' not in markdown


def test_article_header_preserves_publication_date() -> None:
    html = '<header>Site menu</header><article><header><h1>Report</h1>'
    html += '<time>July 24, 2025</time></header><p>' + 'Reported facts. ' * 60
    html += '</p></article>'
    title, markdown = WebFetchTool._extract_static_html(html)
    assert title == 'Report'
    assert 'July 24, 2025' in markdown
    assert 'Site menu' not in markdown


def test_static_html_extraction_prefers_article_and_removes_navigation() -> None:
    html = """
    <html><head><meta property="og:title" content="A detailed article title"></head>
    <body><nav>Navigation should disappear.</nav><article>
    <h1>A detailed article title</h1><p>{body}</p>
    </article><footer>Footer should disappear.</footer></body></html>
    """.format(body="Substantive reported text with names and dates. " * 20)

    result = WebFetchTool._extract_static_html(html)

    assert result is not None
    title, markdown = result
    assert title == "A detailed article title"
    assert "Substantive reported text" in markdown
    assert "Navigation should disappear" not in markdown
    assert "Footer should disappear" not in markdown


@pytest.mark.asyncio
async def test_snapshot_fetch_falls_back_to_live_after_archive_failure() -> None:
    tool = WebFetchTool()
    tool._fetch_async = AsyncMock(
        side_effect=[
            {"url": "archive", "success": False, "error": "archive timeout"},
            {
                "url": "https://example.com/article",
                "title": "A valid live article title",
                "markdown": "Article body. " * 20,
                "metadata": {"method": "robust_fetch_crawl4ai"},
                "success": True,
            },
        ]
    )

    result = await tool.fetch_snapshot_async(
        "https://example.com/article",
        timestamp="20250102000000",
    )

    assert result.success is True
    assert result.metadata["fallback_after_archive_failure"] is True
    assert result.metadata["archive_attempt_error"] == "archive timeout"
    assert tool._fetch_async.await_count == 2
    assert tool._fetch_async.await_args_list[1].kwargs["allow_archive"] is False
