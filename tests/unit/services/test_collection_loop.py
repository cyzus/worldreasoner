"""Collection feedback uses verdicts and preserves bounded round history."""

from types import SimpleNamespace
import json
from unittest.mock import AsyncMock

import pytest

from src.services.evidence_quality.claim_repair import ClaimArticle
from src.services.evidence_quality.collection_loop import CollectExtractVerify, CollectionBatch
from src.services.evidence_quality.event_stages import ResearchContext, StageResult


CONTEXT = ResearchContext(question_id="q", question="Will the museum open this year?")


@pytest.mark.asyncio
async def test_missing_evidence_triggers_collection_with_previous_feedback():
    pending = StageResult(evidence_gaps=[dict(kind="missing_date", claim="Museum opened", query="opening date")])
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(return_value={"queries": ["museum opening", "museum opening date"]})),
                             run=AsyncMock(return_value=pending))
    collect = AsyncMock(side_effect=[
        CollectionBatch(articles=[ClaimArticle(article_id="a", title="First source", content="Article one")]),
        CollectionBatch(articles=[ClaimArticle(article_id="b", title="Second source", content="Article two")]),
    ])
    result = await CollectExtractVerify(stages, collect).run(CONTEXT)
    assert len(result.rounds) == 2
    assert "missing_date" in stages.llm.complete_json.call_args_list[1].args[1]
    assert len(stages.run.call_args_list[1].args[1]) == 2
    assert result.stop_reason == "round_limit"


@pytest.mark.asyncio
async def test_no_eligible_article_does_not_call_event_model():
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(return_value={"queries": ["one", "two"]})), run=AsyncMock())
    collect = AsyncMock(return_value=CollectionBatch(diagnostics={"rejected": "blocked"}))
    result = await CollectExtractVerify(stages, collect, max_rounds=1).run(CONTEXT)
    stages.run.assert_not_called()
    assert result.rounds[0].error == "No eligible cleaned articles collected"


@pytest.mark.asyncio
async def test_collection_rejections_reach_next_planner_even_without_stage_result():
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(
        return_value={'queries': ['one', 'two']})), run=AsyncMock())
    diagnostics = {'rejected': {'https://example.org/article': ['outside_hindsight_reporting_window']}}
    collect = AsyncMock(return_value=CollectionBatch(diagnostics=diagnostics))
    await CollectExtractVerify(stages, collect).run(CONTEXT)
    payload = json.loads(stages.llm.complete_json.call_args_list[1].args[1])
    assert payload['previous_collection']['diagnostics'] == diagnostics
    assert payload['previous_collection']['queries'] == ['one', 'two']
    assert payload['previous_round'] is None
    stages.run.assert_not_called()


@pytest.mark.asyncio
async def test_collection_failure_is_recorded_and_retry_bounded():
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(return_value={"queries": ["one", "two"]})), run=AsyncMock())
    collect = AsyncMock(side_effect=RuntimeError("Search unavailable"))
    result = await CollectExtractVerify(stages, collect).run(CONTEXT)
    assert len(result.rounds) == 2
    assert all(r.error == "Search unavailable" for r in result.rounds)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['collection', 'verification'])
async def test_explicit_budget_stop_propagates_without_false_evidence_verdict(stage):
    class BudgetStop(RuntimeError):
        pass

    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(
        return_value={'queries': ['one', 'two']})), run=AsyncMock())
    collect = AsyncMock(return_value=CollectionBatch(articles=[ClaimArticle(
        article_id='a', title='Source', content='Article')]))
    if stage == 'collection':
        collect.side_effect = BudgetStop('cap reached')
    else:
        stages.run.side_effect = BudgetStop('cap reached')
    with pytest.raises(BudgetStop, match='cap reached'):
        await CollectExtractVerify(stages, collect, stop_exceptions=(BudgetStop,)).run(CONTEXT)
    stages.llm.complete_json.assert_awaited_once()
    collect.assert_awaited_once()


@pytest.mark.asyncio
async def test_planner_failure_preserves_completed_round_and_checkpoint():
    pending = StageResult(evidence_gaps=[dict(kind='missing_date', claim='Opened', query='date')])
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(side_effect=[
        {'queries': ['one', 'two']}, ValueError('schema instead of instance')])),
        run=AsyncMock(return_value=pending))
    collect = AsyncMock(return_value=CollectionBatch(articles=[ClaimArticle(
        article_id='a', title='Source', content='Evidence')]))
    checkpoints = []
    result = await CollectExtractVerify(stages, collect).run(CONTEXT, checkpoint=checkpoints.append)
    assert result.rounds[0].result == pending
    assert result.rounds[1].diagnostics['stage'] == 'query_planning'
    assert result.stop_reason == 'query_planning_failed'
    assert checkpoints[-1] is result


@pytest.mark.asyncio
async def test_resume_uses_saved_round_and_articles_without_repeating_round():
    from src.services.evidence_quality.collection_loop import CollectionLoopResult, CollectionRound

    pending = StageResult(evidence_gaps=[dict(kind='missing_date', claim='Opened', query='date')])
    prior = CollectionLoopResult(rounds=[CollectionRound(queries=['old1', 'old2'],
        new_article_ids=['a'], diagnostics={}, result=pending)])
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(
        return_value={'queries': ['new1', 'new2']})), run=AsyncMock(return_value=pending))
    collect = AsyncMock(return_value=CollectionBatch(articles=[ClaimArticle(
        article_id='b', title='New source', content='New evidence')]))
    result = await CollectExtractVerify(stages, collect).run(CONTEXT,
        initial_articles=[ClaimArticle(article_id='a', title='Old source', content='Old evidence')],
        prior_result=prior)
    assert len(prior.rounds) == 1
    assert len(result.rounds) == 2
    collect.assert_awaited_once()
    assert len(stages.run.call_args.args[1]) == 2


@pytest.mark.asyncio
async def test_planner_budget_stop_is_not_swallowed():
    class BudgetStop(RuntimeError):
        pass
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(side_effect=BudgetStop())))
    with pytest.raises(BudgetStop):
        await CollectExtractVerify(stages, AsyncMock(), stop_exceptions=(BudgetStop,)).run(CONTEXT)


@pytest.mark.asyncio
async def test_accepted_candidate_stops_further_collection():
    accepted = StageResult(candidates=[dict(status="accepted", event=dict(
        title="Museum opens", claim="Museum opened", occurrence_day="2025-01-01",
        date_basis="explicit_occurrence", relevance_reason="Opening date"))])
    stages = SimpleNamespace(llm=SimpleNamespace(complete_json=AsyncMock(return_value={"queries": ["one", "two"]})),
                             run=AsyncMock(return_value=accepted))
    collect = AsyncMock(return_value=CollectionBatch(articles=[ClaimArticle(article_id="a", title="Source", content="Evidence")]))
    result = await CollectExtractVerify(stages, collect).run(CONTEXT)
    assert result.stop_reason == "accepted_candidate"
    collect.assert_awaited_once()
