"""Creation and repair paths share one evidence-preserving wording contract."""

import pytest

from src.pipelines.construction import prompts
from src.services.evidence_quality.claim_repair import CLAIM_REPAIR_INSTRUCTIONS
from src.services.evidence_quality.event_grounding import EventEvidenceExtractor
from src.services.evidence_quality.event_stages import EXTRACT, VERIFY
from src.services.evidence_quality.event_wording import EVENT_WORDING_INSTRUCTIONS


@pytest.mark.parametrize("prompt", [
    EXTRACT,
    CLAIM_REPAIR_INSTRUCTIONS,
    EventEvidenceExtractor._system_prompt(),
    prompts.EVENT_INVENTORY_INSTRUCTIONS,
    prompts.EXPLANATION_INSTRUCTIONS,
    prompts.GRAPH_BUILDER_INSTRUCTIONS,
    prompts.GRAPH_REPAIR_INSTRUCTIONS,
])
def test_event_paths_include_shared_wording_contract(prompt):
    assert EVENT_WORDING_INSTRUCTIONS in prompt


def test_verifier_checks_title_without_rejecting_cosmetic_repetition():
    assert "title and claim together" in VERIFY
    assert "Cosmetic repetition alone does not make an event unsupported" in VERIFY
