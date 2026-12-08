"""Exercise shared event stages at the explanation persistence boundary."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.pipelines.construction.models import AgentUsage, ExplanationDraft
from src.pipelines.construction.orchestrator import ConstructionPipeline
from src.services.evidence_quality.event_stages import Extraction, EventVerdict, STAGES_VERSION
from src.services.pipeline_artifact_service import ArtifactValidationError


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["valid", "rewrite", "irrelevant", "publication_only"])
async def test_shared_stages_control_explanation_persistence(mode):
    pipeline = object.__new__(ConstructionPipeline)
    pipeline.max_explanation_repairs = 1
    pipeline.review_claims = True
    pipeline.dataset_version = "test"
    pipeline.requirements = SimpleNamespace(min_graph_events=2, model_dump=lambda: {})
    calls = []
    article = "The museum opened on 1 January 2025."
    evidence = [dict(alias="A01", article_version_id="v1", title="Museum opens", clean_markdown=article)]

    class Runtime:
        model_id = "mock-model"

        async def run_structured(self, name, instructions, payload, model):
            calls.append(model)
            if model is Extraction:
                return Extraction(events=[dict(title="Museum opens", claim="The museum opened.",
                    occurrence_day="2025-01-01", date_basis="explicit_occurrence",
                    quotes=[dict(article_id="v1", text=article)],
                    date_quotes=[dict(article_id="v1", text=article)],
                    relevance_reason="Opening before deadline")]), AgentUsage()
            if model is EventVerdict:
                return EventVerdict(source_supported=True, entities_supported=True, atomic=True,
                    relevance="irrelevant" if mode == "irrelevant" else "direct", date_supported=True,
                    date_basis="publication_only" if mode == "publication_only" else "explicit_occurrence",
                    identity="not_applicable", reason="Source checked"), AgentUsage()
            candidates = json.loads(payload)["fixed_event_inventory"]["event_candidates"]
            if mode == "rewrite":
                candidates[0]["description"] = "The museum attracted a million visitors."
            return ExplanationDraft(
                sections=[dict(id="S01", text="The museum opened.", citation_aliases=["A01"])],
                event_candidates=candidates,
            ), AgentUsage()

    pipeline.runtime = Runtime()
    pipeline.artifacts = Mock()
    pipeline.artifacts.start_stage_attempt.return_value = SimpleNamespace(id="attempt")
    pipeline.artifacts.save_validated_explanation.side_effect = lambda value: value
    pipeline.db = Mock()
    pipeline._read_dossier = lambda *args: evidence
    pipeline._render_explanation = lambda *args: "The museum opened."
    pipeline._finish_success = Mock()
    pipeline._finish_failure = Mock()
    question = SimpleNamespace(id="question", question_text="Will the museum open by February?",
        resolution_date=datetime(2025, 2, 1, tzinfo=timezone.utc), estimated_start_time=None,
        resolution_criteria=None, options=None)
    pipeline._question_payload = lambda q: {"question": q.question_text}
    args = (SimpleNamespace(id="run"), question, SimpleNamespace(id="dossier"))
    if mode == "valid":
        result = await pipeline._synthesize_explanation(*args)
        assert result.event_candidates[0].description == "The museum opened."
        pipeline.artifacts.save_validated_explanation.assert_called_once()
        pipeline._finish_success.assert_called_once()
    else:
        error = RuntimeError if mode == "rewrite" else ArtifactValidationError
        with pytest.raises(error):
            await pipeline._synthesize_explanation(*args)
        pipeline.artifacts.save_validated_explanation.assert_not_called()
        pipeline._finish_failure.assert_called_once()
    audit = pipeline.db.save.call_args_list[0].args[1]
    assert audit.after["stages"]["version"] == STAGES_VERSION
    assert calls[:2] == [Extraction, EventVerdict]
    if mode in {"irrelevant", "publication_only"}:
        assert ExplanationDraft not in calls
