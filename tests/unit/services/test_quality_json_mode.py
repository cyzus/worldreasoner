"""JSON transport must retain local schema validation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, ValidationError

from src.services.evidence_quality.llm_client import LiteLLMStructuredClient


class Response(BaseModel):
    count: int


@pytest.mark.asyncio
async def test_json_mode_supplies_schema_and_validates_result():
    client = SimpleNamespace(llm_config={"model": "fake"},
                             acomplete=AsyncMock(return_value='{"count": 2}'))
    result = await LiteLLMStructuredClient(client, json_mode=True).complete_json("Review", "Input", Response)
    assert result == {"count": 2}
    kwargs = client.acomplete.call_args.kwargs
    assert kwargs["response_format"] == {"type": "json_object"}
    assert '"count"' in kwargs["messages"][0]["content"]


@pytest.mark.asyncio
async def test_json_mode_does_not_accept_invalid_schema():
    client = SimpleNamespace(llm_config={"model": "fake"},
                             acomplete=AsyncMock(return_value='{"count": "bad"}'))
    with pytest.raises(ValidationError):
        await LiteLLMStructuredClient(client, json_mode=True).complete_json("Review", "Input", Response)


@pytest.mark.asyncio
async def test_native_schema_remains_default():
    client = SimpleNamespace(llm_config={"model": "fake"},
                             acomplete=AsyncMock(return_value='{"count": 2}'))
    await LiteLLMStructuredClient(client).complete_json("Review", "Input", Response)
    # The model is sent as a native json_schema rather than as the class itself,
    # so keywords providers reject can be pruned; this is still schema mode.
    sent = client.acomplete.call_args.kwargs["response_format"]
    assert sent["type"] == "json_schema"
    assert sent["json_schema"]["name"] == "Response"
    assert sent["json_schema"]["schema"]["properties"]["count"]["type"] == "integer"
