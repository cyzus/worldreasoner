"""Unit tests for agents."""

import pytest
from unittest.mock import MagicMock, patch

from src.agents.base import BaseAgent, create_llm_model
from src.agents.web_agent import WebAgent
from src.config import load_config


class TestBaseAgent:
    """Tests for BaseAgent."""

    def test_base_agent_initialization(self):
        """Test that BaseAgent initializes correctly."""
        agent = BaseAgent()

        assert agent is not None
        assert agent.config is not None
        assert agent.llm_model is not None
        assert agent.agent is not None

    def test_tencent_model_uses_tokenhub_openai_route(self, monkeypatch):
        config = load_config()
        monkeypatch.setenv("TENCENT_API_KEY", "test-tokenhub-key")

        with patch("src.agents.base.LiteLLMModel") as model_class:
            create_llm_model(config, model_id="tencent/deepseek-v4-flash")

        _, kwargs = model_class.call_args
        assert kwargs["model_id"] == "openai/deepseek-v4-flash"
        assert kwargs["api_base"] == "https://tokenhub.tencentmaas.com/v1"
        assert kwargs["api_key"] == "test-tokenhub-key"

    def test_llama_3_3_uses_pinned_openrouter_deepinfra_route(
        self, monkeypatch
    ):
        config = load_config()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")

        with patch("src.agents.base.LiteLLMModel") as model_class:
            create_llm_model(
                config,
                model_id="openrouter/meta-llama/llama-3.3-70b-instruct",
            )

        _, kwargs = model_class.call_args
        assert kwargs["model_id"] == (
            "openrouter/meta-llama/llama-3.3-70b-instruct"
        )
        assert kwargs["extra_body"] == {
            "provider": {
                "order": ["deepinfra/turbo"],
                "allow_fallbacks": False,
                "require_parameters": True,
            }
        }
        assert kwargs["tool_choice"] == "auto"

    def test_llama_3_3_requires_openrouter_key(self, monkeypatch):
        config = load_config()
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

        with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
            create_llm_model(
                config,
                model_id="openrouter/meta-llama/llama-3.3-70b-instruct",
            )

    def test_base_agent_with_custom_config(self):
        """Test BaseAgent initialization with custom config."""
        config = load_config()  # Loads from config.example.yaml + config.yaml
        agent = BaseAgent(config=config)

        assert agent.config == config
        assert agent.llm_model is not None

    def test_run_can_continue_memory_with_shorter_step_limit(self):
        agent = BaseAgent.__new__(BaseAgent)
        agent.agent = MagicMock()
        agent.agent.run.return_value = "submitted"
        agent.config = MagicMock()
        agent.config.llm.model = "test-model"
        agent.save_runs = False
        agent._last_usage = None

        with patch("src.agents.base.extract_usage_from_agent", return_value=None):
            result = agent.run(
                "Submit now",
                reset=False,
                max_steps=3,
            )

        assert result == "submitted"
        agent.agent.run.assert_called_once_with(
            "Submit now",
            reset=False,
            max_steps=3,
        )

    def test_run_with_tools_restricts_executor_and_restores_agent(self):
        agent = BaseAgent.__new__(BaseAgent)
        submit_tool = MagicMock()
        search_tool = MagicMock()
        final_tool = MagicMock()
        original_tools = {
            "submit_forecast": submit_tool,
            "web_search": search_tool,
            "final_answer": final_tool,
        }
        inner = MagicMock()
        inner.tools = original_tools
        inner.python_executor = MagicMock()

        def assert_restricted(*args, **kwargs):
            assert set(inner.tools) == {"submit_forecast", "final_answer"}
            return "submitted"

        inner.run.side_effect = assert_restricted
        agent.agent = inner
        agent.config = MagicMock()
        agent.config.llm.model = "test-model"
        agent.save_runs = False
        agent._last_usage = None

        with patch("src.agents.base.extract_usage_from_agent", return_value=None):
            result = agent.run_with_tools(
                "Submit now",
                allowed_tool_names={"submit_forecast"},
                max_steps=5,
            )

        assert result == "submitted"
        assert inner.tools is original_tools
        inner.python_executor.send_tools.assert_called_once_with(original_tools)

    @pytest.mark.asyncio
    @pytest.mark.integration
    def test_base_agent_run(self):
        """Test BaseAgent can run a simple prompt.

        This test makes actual API calls.
        """
        agent = BaseAgent()
        response = agent.run("Hello, how can you assist me today?")

        # Print response for inspection
        print(f"\n{'=' * 60}")
        print(f"BaseAgent Response: {response}")
        print(f"{'=' * 60}\n")

        assert response is not None
        assert isinstance(response, str)
        assert len(response) > 0


class TestWebAgent:
    """Tests for WebAgent."""

    def test_web_agent_initialization(self):
        """Test that WebAgent initializes correctly with web tools."""
        config = load_config()
        agent = WebAgent(config=config)

        assert agent is not None
        assert agent.config is not None
        assert (
            len(agent.agent.tools) >= 2
        )  # Should have WebSearchTool and VisitWebpageTool

    def test_web_agent_has_web_tools(self):
        """Test that WebAgent has the correct web tools."""
        config = load_config()
        agent = WebAgent(config=config)

        # Get tool names (tools might be objects or strings)
        tool_names = []
        for tool in agent.agent.tools:
            if hasattr(tool, "name"):
                tool_names.append(tool.name)
            elif isinstance(tool, str):
                tool_names.append(tool)

        # Print for debugging
        print(f"\nTool names: {tool_names}")
        print(f"Tools type: {type(agent.agent.tools)}")

        # Check that web tools are present
        assert len(agent.agent.tools) >= 2
        assert any(
            "web" in str(name).lower() or "search" in str(name).lower()
            for name in tool_names
        )

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.slow
    def test_web_agent_run(self):
        """Test WebAgent can run a web search task.

        This test makes actual API calls and web requests.
        Mark as slow since it involves web scraping.
        """
        config = load_config()
        agent = WebAgent(config=config)
        response = agent.run("Find the latest news on climate change and summarize it.")

        # Print response for inspection
        print(f"\n{'=' * 60}")
        print(f"WebAgent Response: {response}")
        print(f"{'=' * 60}\n")

        assert response is not None
        assert isinstance(response, str)
        assert len(response) > 0
