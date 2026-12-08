"""Keep date/relevance clarification distinct from relaxing factual gates."""

from src.services.evidence_quality.event_stages import EXTRACT, VERIFY, STAGES_VERSION


def test_release_instruction_separates_measurement_and_disclosure():
    assert STAGES_VERSION == 'question-aware-events-v5-disclosure-context'
    assert 'underlying measurement period' in EXTRACT
    assert 'in\nboth title and claim' in EXTRACT
    assert 'not the underlying measurement or private-action day' in VERIFY


def test_intermediate_relevance_does_not_assert_causality():
    assert 'Direct relevance does not require resolving the question' in VERIFY
    assert 'generic topic context remains background' in VERIFY
    assert 'establishes causal importance' in VERIFY


def test_mutable_result_widget_cannot_inherit_preview_timestamp():
    assert 'subsequently updated result widget' in EXTRACT
    assert "mutable result widget does not inherit a preview's timestamp" in VERIFY
