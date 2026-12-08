import json

from src.core.alias_registry import AliasRegistry
from src.tools.base.output_models import ForecastEventOutput
from src.tools.reasoning.propose_subgraph import ProposeSubgraphTool


class _EventTool:
    def forward(self, **kwargs):
        return ForecastEventOutput(
            status="created",
            event={"id": "forecast-event-1", "title": kwargs["title"]},
        )


class _CausalTool:
    def forward(self, **kwargs):
        raise AssertionError("No edges should be created in this test")


def test_registers_nested_forecast_event_id() -> None:
    registry = AliasRegistry()
    tool = ProposeSubgraphTool(
        event_identifier_tool=_EventTool(),
        causal_reasoner_tool=_CausalTool(),
        alias_registry=registry,
    )

    result = tool.forward(
        json.dumps(
            {
                "events": [
                    {
                        "alias": "E1",
                        "title": "A supported event",
                        "description": "Event details",
                        "domain": "general",
                        "occurred_date": "2025-01-01T00:00:00Z",
                    }
                ],
                "edges": [],
            }
        )
    )

    assert result.events_created == 1
    assert result.failed_items == []
    assert result.alias_map == {"E1": "forecast-event-1"}
    assert registry.resolve("E1") == "forecast-event-1"
