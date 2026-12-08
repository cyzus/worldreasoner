from src.pipelines.prompts.forecast import FORCED_SUBMISSION, WITH_CAUSAL_TOOLS


def test_subgraph_example_uses_named_argument() -> None:
    assert "propose_forecast_subgraph(subgraph_json='{" in WITH_CAUSAL_TOOLS
    assert "propose_forecast_subgraph('{" not in WITH_CAUSAL_TOOLS


def test_terminal_phase_forbids_more_research() -> None:
    assert "Do not search, fetch, inspect, or modify the graph" in FORCED_SUBMISSION
    assert "call submit_forecast" in FORCED_SUBMISSION
    assert "articles_accessed=[...]" in FORCED_SUBMISSION
    assert "Do not pass question_id" in FORCED_SUBMISSION
