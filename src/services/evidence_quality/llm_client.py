"""Small structured-LLM interface shared by dataset quality passes."""

import json
from typing import Any, Dict, List, Optional, Protocol, Type

from pydantic import BaseModel

from src.core.llm import LiteLLMClient, parse_json_response


class StructuredLLM(Protocol):
    """Dependency-injection boundary for testable quality passes."""

    model_name: str

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[BaseModel]] = None,
    ) -> Dict[str, Any]:
        """Return one JSON object."""


# Gemini rejects an array bound in a response schema with a bare
# INVALID_ARGUMENT, which would fail every structured call. Dropping these from
# the wire schema is safe: the response is still validated against the full
# model below, so a bound the provider never saw is still enforced here.
UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({"maxItems", "minItems"})


def wire_schema(response_model: Type[BaseModel]) -> Dict[str, Any]:
    """Return a response schema without keywords providers reject."""

    def prune(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: prune(value) for key, value in node.items()
                    if key not in UNSUPPORTED_SCHEMA_KEYWORDS}
        if isinstance(node, list):
            return [prune(value) for value in node]
        return node

    return {"type": "json_schema",
            "json_schema": {"name": response_model.__name__,
                            "schema": prune(response_model.model_json_schema())}}


class LiteLLMStructuredClient:
    """StructuredLLM adapter around the project's LiteLLM client."""

    def __init__(self, llm_client: LiteLLMClient, json_mode: bool = False) -> None:
        self.client = llm_client
        self.json_mode = json_mode
        self.model_name = str(llm_client.llm_config.get("model", "unknown"))

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[BaseModel]] = None,
    ) -> Dict[str, Any]:
        if self.json_mode and response_model is not None:
            system_prompt += "\nReturn a JSON data instance conforming to the schema below. Do not echo the schema or its properties/type definitions:\n" + json.dumps(response_model.model_json_schema())
        messages: List[Dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = await self.client.acomplete(
            messages=messages,
            response_format={"type": "json_object"} if self.json_mode
            else (wire_schema(response_model) if response_model is not None
                  else {"type": "json_object"}),
        )
        result = parse_json_response(response)
        if (
            isinstance(result, list)
            and len(result) == 1
            and isinstance(result[0], dict)
        ):
            result = result[0]
        if not isinstance(result, dict):
            raise ValueError(
                "Quality pass must return a JSON object or a single-object list; "
                f"received {type(result).__name__}"
            )
        if response_model is not None:
            return response_model.model_validate(result).model_dump()
        return result
