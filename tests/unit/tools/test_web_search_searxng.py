"""SearXNG request configuration tests."""

from unittest.mock import Mock

from src.tools.collectors.web_search import WebSearchTool


def test_structured_search_sends_engine_allowlist_and_category(
    monkeypatch,
) -> None:
    """A pinned engine list must not cancel the caller's category.

    Dropping the category whenever engines were configured turned every news
    search into a general web search, which returns entity homepages instead of
    event reporting.
    """
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://127.0.0.1:2077")
    monkeypatch.setenv("SEARXNG_ENGINES", "duckduckgo,bing,google")
    response = Mock()
    response.status_code = 200
    response.text = '{"results": []}'
    response.raise_for_status.return_value = None
    client = Mock()
    client.get.return_value = response
    monkeypatch.setattr(
        "src.tools.collectors.web_search.httpx.Client",
        lambda **_: client,
    )

    tool = WebSearchTool()
    assert tool._get_structured_results("test query", categories="news") == []

    client.get.assert_called_once_with(
        "/search",
        params={
            "q": "test query",
            "format": "json",
            "page": 1,
            "engines": "duckduckgo,bing,google",
            "categories": "news",
        },
    )


def test_backend_available_requires_nonempty_results(monkeypatch) -> None:
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://127.0.0.1:2077")
    monkeypatch.setenv("SEARXNG_ENGINES", "bing")
    response = Mock()
    response.text = '{"results": [], "unresponsive_engines": []}'
    response.raise_for_status.return_value = None
    client = Mock()
    client.get.return_value = response
    monkeypatch.setattr(
        "src.tools.collectors.web_search.httpx.Client",
        lambda **_: client,
    )

    tool = WebSearchTool()
    assert tool.backend_available() is False
    client.get.assert_called_once_with(
        "/search",
        params={
            "q": "WorldReasoner forecasting benchmark",
            "format": "json",
            "language": "en",
            "engines": "bing",
        },
    )


def test_backend_available_accepts_nonempty_results(monkeypatch) -> None:
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://127.0.0.1:2077")
    monkeypatch.setenv("SEARXNG_ENGINES", "bing")
    response = Mock()
    response.text = '{"results": [{"title": "WorldReasoner"}]}'
    response.raise_for_status.return_value = None
    client = Mock()
    client.get.return_value = response
    monkeypatch.setattr(
        "src.tools.collectors.web_search.httpx.Client",
        lambda **_: client,
    )

    tool = WebSearchTool()
    assert tool.backend_available() is True


def test_configured_searxng_does_not_fall_back_to_another_provider(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://127.0.0.1:2077")
    response = Mock()
    response.status_code = 200
    response.text = '{"results": []}'
    response.raise_for_status.return_value = None
    client = Mock()
    client.get.return_value = response
    monkeypatch.setattr(
        "src.tools.collectors.web_search.httpx.Client",
        lambda **_: client,
    )

    tool = WebSearchTool()
    assert tool.forward("no matches") == "No results found for query: 'no matches'"
    assert not hasattr(tool, "fallback_tool")


def test_structured_search_normalizes_language_name(monkeypatch) -> None:
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://127.0.0.1:2077")
    monkeypatch.setenv("SEARXNG_ENGINES", "bing")
    response = Mock()
    response.status_code = 200
    response.text = '{"results": []}'
    response.raise_for_status.return_value = None
    client = Mock()
    client.get.return_value = response
    monkeypatch.setattr(
        "src.tools.collectors.web_search.httpx.Client",
        lambda **_: client,
    )

    tool = WebSearchTool()
    tool.search_structured("test query", language="English")

    client.get.assert_called_once_with(
        "/search",
        params={
            "q": "test query",
            "format": "json",
            "page": 1,
            "engines": "bing",
            "language": "en",
        },
    )
