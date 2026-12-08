"""Shared stages keep evidence, relevance, identity and date decisions separate."""

from datetime import date

import pytest

from src.services.evidence_quality.claim_repair import ClaimArticle, ClaimInput
from src.services.evidence_quality.event_stages import (
    EventStages, EventVerdict, Extraction, GroundedEvent, ResearchContext,
)


CONTEXT = ResearchContext(question_id="q", question="Will the museum open by February?",
                          resolution_date=date(2025, 2, 1))
ARTICLES = [ClaimArticle(article_id="a", title="Museum opens",
                        content="The museum opened on 1 January 2025.")]


def event(**changes):
    payload = dict(title="Museum opens", claim="The museum opened.",
        occurrence_day="2025-01-01", date_basis="explicit_occurrence",
        quotes=[dict(article_id="a", text=ARTICLES[0].content)],
        date_quotes=[dict(article_id="a", text=ARTICLES[0].content)],
        relevance_reason="Confirms opening before the deadline.")
    return GroundedEvent(**{**payload, **changes})


def verdict(**changes):
    payload = dict(source_supported=True, entities_supported=True, atomic=True,
        relevance="direct", date_supported=True, date_basis="explicit_occurrence",
        identity="not_applicable", reason="Article establishes the occurrence and day.")
    return EventVerdict(**{**payload, **changes})


class FakeLLM:
    model_name = "fake"

    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    async def complete_json(self, system_prompt, user_prompt, response_model=None):
        self.calls.append((response_model, user_prompt))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response.model_dump(mode="json")


@pytest.mark.asyncio
async def test_accepts_day_precision_and_supplies_question_context():
    llm = FakeLLM([Extraction(events=[event()]), verdict()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "accepted"
    assert result.candidates[0].event.occurrence_day == date(2025, 1, 1)
    assert all(CONTEXT.question in payload for _, payload in llm.calls)


@pytest.mark.asyncio
async def test_relative_date_without_verified_metadata_cannot_pass_model_verdict():
    llm = FakeLLM([Extraction(events=[event(date_basis="relative_context")]),
                   verdict(date_basis="relative_context")])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "needs_evidence"
    assert not result.candidates[0].verdict.date_supported
    assert "verified publication context" in result.candidates[0].errors[0]


@pytest.mark.asyncio
async def test_missing_evidence_explanation_is_preserved_for_recollection():
    reason = 'The article describes an announcement, not the claimed opening.'
    llm = FakeLLM([Extraction(events=[], evidence_gaps=[reason])])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.extraction_evidence_gaps == [reason]
    assert result.candidates == []
    assert result.evidence_gaps[0].kind == 'no_occurrence'
    assert len(llm.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes,status", [
    ({"source_supported": False}, "needs_evidence"),
    ({"entities_supported": False}, "needs_evidence"),
    ({"date_basis": "publication_only"}, "needs_evidence"),
    ({"date_supported": False}, "needs_evidence"),
    ({"relevance": "background"}, "excluded"),
    ({"relevance": "irrelevant"}, "excluded"),
    ({"atomic": False}, "excluded"),
])
async def test_routes_distinct_failure_types(changes, status):
    llm = FakeLLM([Extraction(events=[event()]), verdict(**changes)])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == status
    assert bool(result.evidence_gaps) == (status == "needs_evidence")


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["narrowed", "replacement", "not_applicable"])
async def test_existing_event_identity_requires_separate_acceptance(identity):
    llm = FakeLLM([Extraction(events=[event()]), verdict(identity=identity)])
    original = ClaimInput(title="Museum", description="Museum opens and revitalizes city")
    result = await EventStages(llm).run(CONTEXT, ARTICLES, original)
    assert result.candidates[0].status == "needs_identity_review"
    assert original.description == "Museum opens and revitalizes city"


@pytest.mark.asyncio
async def test_opt_in_split_verifies_each_child_and_keeps_identity_review():
    import json
    source = ClaimArticle(article_id='a', title='Openings',
                          content='The museum opened on 1 January 2025. The gallery opened on 2 January 2025.')
    first = event()
    second = event(title='Gallery opens', claim='The gallery opened.', occurrence_day='2025-01-02',
                   quotes=[dict(article_id='a', text='The gallery opened on 2 January 2025.')],
                   date_quotes=[dict(article_id='a', text='The gallery opened on 2 January 2025.')])
    original = ClaimInput(title='Openings', description='The museum and gallery opened.')
    llm = FakeLLM([Extraction(events=[first, second]), verdict(identity='narrowed'), verdict(identity='narrowed')])
    result = await EventStages(llm, repair_max_occurrences=3).run(CONTEXT, [source], original)
    assert [c.status for c in result.candidates] == ['needs_identity_review', 'needs_identity_review']
    assert [model for model, _ in llm.calls] == [Extraction, EventVerdict, EventVerdict]
    assert all(json.loads(payload)['original_event']['description'] == original.description for _, payload in llm.calls)
    assert json.loads(llm.calls[0][1])['repair_max_occurrences'] == 3


@pytest.mark.asyncio
async def test_default_still_rejects_multiple_repair_occurrences():
    llm = FakeLLM([Extraction(events=[event(), event(claim='Another event')])])
    original = ClaimInput(title='Museum', description='The museum opened.')
    result = await EventStages(llm, max_attempts=1).run(CONTEXT, ARTICLES, original)
    assert not result.candidates
    assert 'at most 1' in result.extraction_errors[0]
    assert len(llm.calls) == 1


def test_repair_split_limit_is_bounded():
    with pytest.raises(ValueError, match='bounded repair'):
        EventStages(FakeLLM([]), repair_max_occurrences=4)


@pytest.mark.asyncio
async def test_repairs_bad_quote_without_regenerating_inventory():
    bad = event(quotes=[dict(article_id="a", text="Invented passage")])
    llm = FakeLLM([Extraction(events=[bad]), event(), verdict()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "accepted"
    assert [model for model, _ in llm.calls] == [Extraction, GroundedEvent, EventVerdict]


@pytest.mark.asyncio
async def test_unknown_day_is_retained_as_evidence_gap():
    candidate = event(occurrence_day=None, date_basis="unknown", date_quotes=[])
    llm = FakeLLM([Extraction(events=[candidate]), verdict(date_supported=False, date_basis="unknown")])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].event.occurrence_day is None
    assert result.evidence_gaps[0].kind == "missing_date"


@pytest.mark.asyncio
async def test_post_resolution_occurrence_is_excluded():
    llm = FakeLLM([Extraction(events=[event(occurrence_day="2026-01-01")]), verdict()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "excluded"


@pytest.mark.asyncio
async def test_empty_inventory_requests_evidence_not_padding():
    llm = FakeLLM([Extraction()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates == []
    assert result.evidence_gaps[0].kind == "no_occurrence"
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_malformed_extraction_retries_are_bounded():
    llm = FakeLLM([ValueError("bad schema"), ValueError("bad schema")])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.attempts == 2
    assert len(result.extraction_errors) == 2


@pytest.mark.asyncio
async def test_duplicate_claim_never_receives_second_verification():
    llm = FakeLLM([Extraction(events=[event(), event()]), verdict()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert [item.status for item in result.candidates] == ["accepted", "excluded"]
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_one_invalid_candidate_does_not_discard_valid_candidate():
    bad = event(claim="A different event", quotes=[])
    llm = FakeLLM([Extraction(events=[event(), bad]), verdict(), bad])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert [item.status for item in result.candidates] == ["accepted", "failed"]


@pytest.mark.asyncio
async def test_existing_inventory_enables_semantic_duplicate_check():
    context = CONTEXT.model_copy(update={"existing_events": ["The opening happened on January 1."]})
    llm = FakeLLM([Extraction(events=[event()]), verdict(duplicate_of=context.existing_events[0])])
    result = await EventStages(llm).run(context, ARTICLES)
    assert result.candidates[0].status == "excluded"


@pytest.mark.asyncio
async def test_quote_retry_cannot_substitute_another_claim():
    bad = event(quotes=[])
    llm = FakeLLM([Extraction(events=[bad]), event(claim="A different occurrence")])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "failed"
    assert result.candidates[0].event.claim == bad.claim


@pytest.mark.asyncio
async def test_repeated_multiple_repair_candidates_are_not_accepted():
    multiple = Extraction(events=[event(), event(claim="Another event")])
    llm = FakeLLM([multiple, multiple])
    result = await EventStages(llm).run(CONTEXT, ARTICLES,
        ClaimInput(title="Museum", description="The museum opened."))
    assert not result.candidates
    assert len(result.extraction_errors) == 2


@pytest.mark.asyncio
async def test_verifier_schema_failure_retries_then_preserves_candidate():
    llm = FakeLLM([Extraction(events=[event()]), ValueError("Malformed verdict"), verdict()])
    result = await EventStages(llm).run(CONTEXT, ARTICLES)
    assert result.candidates[0].status == "accepted"
    assert len(llm.calls) == 3
