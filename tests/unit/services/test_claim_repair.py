"""Claim repair cannot silently substitute events or invent supporting text."""
import pytest

from src.services.evidence_quality.claim_repair import (
    ClaimArticle, ClaimInput, ClaimReview, ClaimRepairService,
    claim_fingerprint, validate_claim_review,
)


def example():
    claim = ClaimInput(title="Museum opens",description="The museum opened a gallery.")
    articles = [ClaimArticle(article_id="a1",title="Opening",content="The museum opened a gallery.")]
    result = dict(decision="keep",same_event_identity=True,change_type="none",
        supporting_quotes=[dict(article_id="a1",text=articles[0].content)],
        date_status="unknown",changes_and_reason="The article supports the opening but gives no date.")
    return claim,articles,result


def test_supported_event_can_have_unknown_date():
    claim,articles,result=example()
    validate_claim_review(ClaimReview(**result),claim,articles)


@pytest.mark.parametrize("changes", [
    {"same_event_identity":False},
    {"change_type":"identity_change"},
    {"revised_claim":"Another event happened."},
    {"supporting_quotes":[{"article_id":"a1","text":"An invented quote"}]},
    {"supporting_quotes":[{"article_id":"missing","text":"The museum opened a gallery."}]},
    {"proposed_date":"2025-01-01"},
    {"date_status":"supported"},
    {"decision":"minimally_revise"},
])
def test_rejects_unsafe_proposals(changes):
    claim,articles,result=example()
    result.update(changes)
    with pytest.raises(ValueError):
        validate_claim_review(ClaimReview(**result),claim,articles)


def test_resume_key_changes_with_evidence_and_model():
    claim,articles,_=example()
    key=claim_fingerprint(claim,articles,"model-a")
    assert key!=claim_fingerprint(claim,articles,"model-b")
    revised=[articles[0].model_copy(update={"content":"Different evidence"})]
    assert key!=claim_fingerprint(claim,revised,"model-a")


@pytest.mark.asyncio
async def test_review_sends_full_article_and_does_not_mutate_claim():
    claim,articles,result=example()
    class FakeLLM:
        model_name="test"
        async def complete_json(self,**kwargs):
            assert articles[0].content in kwargs['user_prompt']
            assert kwargs['response_model'] is ClaimReview
            return result
    before=claim.model_dump()
    await ClaimRepairService(FakeLLM()).review(claim,articles)
    assert claim.model_dump()==before


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,date_status,expected_errors", [
    ("keep","supported",False), ("keep","unknown",True),
    ("minimally_revise","supported",True),
])
async def test_construction_gates_unresolved_candidates(decision,date_status,expected_errors):
    from types import SimpleNamespace
    from src.pipelines.construction.orchestrator import ConstructionPipeline
    from src.pipelines.construction.models import AgentUsage
    claim,articles,result=example()
    result.update(decision=decision,date_status=date_status)
    if date_status=="supported":
        result['date_quotes']=result['supporting_quotes']
    if decision=='minimally_revise':
        result.update(revised_title='Gallery opening',revised_claim=claim.description,change_type='clarification')
    class Runtime:
        async def run_structured(self,*args):
            return ClaimReview(**result),AgentUsage()
    saved=[]
    pipeline=object.__new__(ConstructionPipeline)
    pipeline.runtime=Runtime()
    pipeline.dataset_version='test'
    pipeline.db=SimpleNamespace(save=lambda model,record:saved.append(record))
    from datetime import datetime, timezone
    event=SimpleNamespace(alias='E01',title=claim.title,description=claim.description,
        occurred_date=datetime(2025,1,1,tzinfo=timezone.utc),evidence_refs=[SimpleNamespace(article_version_id='a1')])
    evidence=[dict(article_version_id='a1',title='Opening',clean_markdown=articles[0].content)]
    errors,_=await pipeline._review_candidates(SimpleNamespace(id='run'),SimpleNamespace(event_candidates=[event]),evidence)
    assert bool(errors)==expected_errors
    assert len(saved)==1 and not saved[0].applied


@pytest.mark.parametrize("passage,support_type,expected", [
    ("The museum opened a gallery.","direct",False),
    (None,"direct",True),
    ("Invented quotation","direct",True),
    ("The museum opened a gallery.","contextual",True),
])
def test_generation_requires_traceable_direct_quote(passage,support_type,expected):
    from types import SimpleNamespace
    from src.services.evidence_quality.claim_repair import candidate_quote_errors
    ref=SimpleNamespace(article_version_id='v1',article_alias='A01',passage=passage,support_type=support_type)
    candidate=SimpleNamespace(alias='E01',evidence_refs=[ref])
    evidence=[dict(article_version_id='v1',alias='A01',clean_markdown='The museum opened a gallery.')]
    assert bool(candidate_quote_errors([candidate],evidence))==expected
