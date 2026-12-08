"""Plain backend queries preserve entity targeting without date operators."""

from src.pipelines.construction.models import SearchQuery
from src.pipelines.construction.orchestrator import ConstructionPipeline
from unittest.mock import Mock


def test_plain_query_strips_operators_but_keeps_required_entities():
    pipeline = object.__new__(ConstructionPipeline)
    pipeline.search_date_operators = False
    query = SearchQuery(query="goal after:2026-02-20 before:2026-02-23",
                        rationale="Find match report", required_entities=["Erik Haula"])
    assert pipeline._build_search_query(None, query) == 'goal "Erik Haula"'


def test_configured_search_does_not_silently_switch_provider(monkeypatch):
    pipeline = object.__new__(ConstructionPipeline)
    pipeline.max_search_results = 2
    search = Mock(use_searxng=True)
    search._get_structured_results.return_value = []
    monkeypatch.setattr('src.pipelines.construction.orchestrator.WebSearchTool', lambda: search)
    fallback = Mock(side_effect=AssertionError('Unexpected provider fallback'))
    monkeypatch.setattr('src.pipelines.construction.orchestrator.SmolWebSearchTool', fallback)
    assert pipeline._search('Brazil IPCA February 2025') == []
    fallback.assert_not_called()
