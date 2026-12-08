"""Wire-schema pruning for providers that reject array bounds."""

import json
from typing import List, Optional

import pytest
from pydantic import BaseModel, Field

from src.services.evidence_quality.llm_client import LiteLLMStructuredClient, wire_schema


class Leaf(BaseModel):
    text: str = Field(min_length=1)


class Bounded(BaseModel):
    items: List[Leaf] = Field(default_factory=list, max_length=24)
    tags: List[str] = Field(default_factory=list, min_length=1)
    note: Optional[str] = None


def _keywords(node, found=None):
    found = set() if found is None else found
    if isinstance(node, dict):
        found.update(node.keys())
        for value in node.values():
            _keywords(value, found)
    elif isinstance(node, list):
        for value in node:
            _keywords(value, found)
    return found


def test_array_bounds_are_removed_from_the_wire_schema():
    assert {"maxItems", "minItems"} & _keywords(Bounded.model_json_schema())
    assert not {"maxItems", "minItems"} & _keywords(wire_schema(Bounded))


def test_pruning_reaches_nested_definitions_not_only_the_top_level():
    schema = wire_schema(Bounded)["json_schema"]["schema"]
    assert "$defs" in schema and "Leaf" in schema["$defs"]
    assert "maxItems" not in _keywords(schema["$defs"])


def test_other_constraints_survive_so_the_model_still_guides_the_provider():
    keywords = _keywords(wire_schema(Bounded))
    assert "minLength" in keywords
    assert "properties" in keywords


def test_the_schema_is_named_after_the_response_model():
    assert wire_schema(Bounded)["json_schema"]["name"] == "Bounded"
    assert wire_schema(Bounded)["type"] == "json_schema"


class _Recorder:
    llm_config = {"model": "gemini/test"}

    def __init__(self, response):
        self.response, self.response_format = json.dumps(response), None

    async def acomplete(self, messages, response_format=None):
        self.response_format = response_format
        return self.response


@pytest.mark.asyncio
async def test_a_bound_the_provider_never_saw_is_still_enforced_locally():
    """Stripping maxItems relaxes the request, never the accepted response."""
    oversized = {"items": [{"text": "x"}] * 25, "tags": ["a"]}
    client = LiteLLMStructuredClient(_Recorder(oversized))
    with pytest.raises(Exception):
        await client.complete_json("system", "user", Bounded)
    assert "maxItems" not in _keywords(client.client.response_format)


@pytest.mark.asyncio
async def test_a_conforming_response_is_returned_unchanged():
    payload = {"items": [{"text": "x"}], "tags": ["a"], "note": None}
    client = LiteLLMStructuredClient(_Recorder(payload))
    assert (await client.complete_json("s", "u", Bounded))["tags"] == ["a"]


@pytest.mark.asyncio
async def test_json_mode_keeps_its_plain_object_format():
    client = LiteLLMStructuredClient(_Recorder({"items": [], "tags": ["a"]}),
                                     json_mode=True)
    await client.complete_json("s", "u", Bounded)
    assert client.client.response_format == {"type": "json_object"}
