import json

import pytest

from tests.unit.services.test_event_stages import CONTEXT, ARTICLES, FakeLLM, event, verdict
from src.services.evidence_quality.event_stages import EventStages, Extraction
from src.services.evidence_quality.claim_repair import ClaimInput


@pytest.mark.asyncio
async def test_question_recovery_has_no_original_claim_in_model_payload():
    llm = FakeLLM([Extraction(events=[event()]), verdict()])
    await EventStages(llm).run(CONTEXT, ARTICLES, None)
    assert json.loads(llm.calls[0][1])['original_event'] is None
    assert json.loads(llm.calls[0][1])['context']['question'] == CONTEXT.question


@pytest.mark.asyncio
async def test_default_repair_still_preserves_original_claim():
    original = ClaimInput(title='Museum opens', description='The museum opened.', occurred_date='2025-01-01')
    llm = FakeLLM([Extraction(events=[event()]), verdict(identity='same')])
    await EventStages(llm).run(CONTEXT, ARTICLES, original)
    assert json.loads(llm.calls[0][1])['original_event']['title'] == 'Museum opens'
