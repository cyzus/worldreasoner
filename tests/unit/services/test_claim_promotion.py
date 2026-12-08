"""Automatic application requires a separate approval and unchanged inputs."""
from datetime import datetime, timezone

import pytest

from src.core.database import GenericDatabase
from src.domain.models import Event, DatasetRepairRecord
from src.services.evidence_quality.claim_repair import ClaimArticle, ClaimReview
from src.services.evidence_quality.claim_promotion import ClaimPromotionService, event_claim


@pytest.fixture
def setup(tmp_path):
    db=GenericDatabase(tmp_path/'promotion.db')
    db.initialize_all_tables()
    event=Event(id='event1',title='Museum gallery opens',description='The museum opened a new gallery.',
        domain='general',event_type='milestone',occurred_date=datetime(2025,1,1,tzinfo=timezone.utc))
    db.save(Event,event)
    article=ClaimArticle(article_id='a1',title='Gallery opens',content='The museum opened a new art gallery on 1 January 2025.')
    quote={'article_id':'a1','text':article.content}
    proposal=ClaimReview(decision='minimally_revise',revised_title='Museum art gallery opens',
        revised_claim='The museum opened a new art gallery.',same_event_identity=True,
        change_type='clarification',supporting_quotes=[quote],date_quotes=[quote],
        date_status='supported',changes_and_reason='Clarify the gallery type.')
    return db,event,article,proposal


class Verifier:
    model_name='test-independent'
    def __init__(self,proposal,approved=True):
        self.proposal=proposal
        self.approved=approved
        self.calls=0
    async def complete_json(self,**kwargs):
        self.calls+=1
        assessment=self.proposal.model_copy(update={'decision':'keep','change_type':'none',
            'revised_title':None,'revised_claim':None})
        return dict(same_event_identity=self.approved,preserves_graph_meaning=self.approved,
                    substantive_narrowing=False,assessment=assessment.model_dump())


@pytest.mark.asyncio
async def test_applies_independently_approved_revision_with_audit(setup):
    db,event,article,proposal=setup
    before=event.model_dump(mode='json')
    verifier=Verifier(proposal)
    record=await ClaimPromotionService(db,'new-version',verifier).promote(event.id,event_claim(event),proposal,[article])
    assert record.applied and verifier.calls==1
    assert record.before==before
    revised=db.get(Event,event.id)
    assert revised.description==proposal.revised_claim
    assert revised.occurred_date==event.occurred_date
    assert revised.metadata['claim_promotion_pending_eligibility']
    assert db.get(DatasetRepairRecord,record.id).applied


@pytest.mark.asyncio
async def test_independent_disagreement_does_not_apply(setup):
    db,event,article,proposal=setup
    record=await ClaimPromotionService(db,'new',Verifier(proposal,False)).promote(event.id,event_claim(event),proposal,[article])
    assert not record.applied
    assert db.get(Event,event.id).description==event.description


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['unknown_date','substantive','stale'])
async def test_unsafe_proposals_do_not_call_model(setup,change):
    db,event,article,proposal=setup
    original=event_claim(event)
    if change=='unknown_date':
        proposal=proposal.model_copy(update={'date_status':'unknown'})
    elif change=='substantive':
        proposal=proposal.model_copy(update={'change_type':'substantive_narrowing'})
    else:
        event.description='A different event description was saved.'
        db.save(Event,event)
    verifier=Verifier(proposal)
    with pytest.raises(ValueError):
        await ClaimPromotionService(db,'new',verifier).promote(event.id,original,proposal,[article])
    assert verifier.calls==0
