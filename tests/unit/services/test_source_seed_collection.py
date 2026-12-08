from unittest.mock import AsyncMock, Mock

import pytest

from src.pipelines.construction.event_collection import EventEvidenceCollector


@pytest.mark.asyncio
async def test_source_only_collection_preserves_quality_gates():
    pipeline = Mock()
    pipeline._collect_search_results = AsyncMock(return_value=([], {'blocked': ['invalid']}))
    pipeline._clean_articles = AsyncMock(return_value=[])
    question = Mock()
    collector = EventEvidenceCollector(pipeline, question)
    result = await collector.collect_sources()
    pipeline._collect_search_results.assert_awaited_once_with(
        question, None, collector.seen_urls, include_source_urls=True)
    pipeline._clean_articles.assert_awaited_once_with([])
    assert result.articles == []
    assert result.diagnostics['rejected'] == {'blocked': ['invalid']}
