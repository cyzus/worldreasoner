from datetime import datetime, timezone
from copy import deepcopy

import pytest

from src.core.database import GenericDatabase
from src.domain.models import CausalHypothesis, DatasetRepairRecord, Event, EventOutcomeImpact, Question
from src.services.evidence_quality.replacement_graph import ReplacementGraph, commit_graph, validate_graph, conservative_assessment_subset


@pytest.fixture
def context(tmp_path):
    db = GenericDatabase(tmp_path / 'test.db')
    db.initialize_all_tables()
    question = Question(id='q1', question_text='Will the gallery open by February?', question_type='binary',
        domain='general', difficulty=1, source='test', resolution_date=datetime(2025, 2, 1, tzinfo=timezone.utc))
    old = Event(id='old', title='Gallery scheduled to open', description='The gallery was scheduled to open.',
        event_type='milestone', domain='general')
    outcome = Event(id='outcome', title='Gallery is open', description='The gallery has opened by February.',
        event_type='outcome', domain='general', is_outcome=True, is_actual_outcome=True,
        occurred_date=question.resolution_date)
    for model, item in [(Question, question), (Event, old), (Event, outcome)]:
        db.save(model, item)
    quote = {'article_id': 'a1', 'text': 'The gallery opened on January 1, 2025.'}
    rows = {'E01': {'candidate_id': 'candidate_123', 'event': {'title': 'Gallery opens to visitors',
        'claim': 'The gallery opened to visitors on January 1.', 'occurrence_day': '2025-01-01'},
        'context': {'resolution_date': '2025-02-01'}, 'original_events': [{'event_id': 'old'}]}}
    articles = {'a1': {'content': quote['text']}}
    graph = ReplacementGraph.model_validate({'decisions': [{'alias': 'E01', 'action': 'accept',
        'reason': 'Source reports opening.', 'source_supported': True, 'date_supported': True,
        'relevant': True, 'quotes': [quote], 'date_quotes': [quote]}],
        'impacts': [{'event_alias': 'E01', 'outcome_alias': 'O01', 'direction': 'positive',
        'magnitude': 0.8, 'confidence': 0.8, 'reasoning': 'Reports actual opening.', 'quotes': [quote]}]})
    return db, question, rows, {'O01': outcome}, articles, graph, {'old': old.model_dump(mode='json')}


def test_commit_replaces_reference_without_reusing_old_id(context):
    db, question, rows, outcomes, articles, graph, originals = context
    record = commit_graph(
        db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    assert record.applied
    assert db.get(Event, 'repaired_123').description == rows['E01']['event']['claim']
    assert db.get(Event, 'old').metadata['superseded_by_event_ids'] == ['repaired_123']
    assert db.get(Question, 'q1').related_event_ids == ['repaired_123']
    assert len(db.get_many(EventOutcomeImpact)) == 1
    again = commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    assert again.id == record.id
    assert len(db.get_many(EventOutcomeImpact)) == 1


def test_unsupported_date_prevents_all_writes(context):
    db, question, rows, outcomes, articles, graph, originals = context
    graph.decisions[0].date_supported = False
    with pytest.raises(ValueError, match='requires factual'):
        commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    assert db.get(Event, 'repaired_123') is None
    assert db.get(Event, 'old').model_dump(mode='json') == originals['old']


def test_unknown_impact_target_is_rejected(context):
    _, _, rows, outcomes, articles, graph, _ = context
    graph.impacts[0].outcome_alias = 'invented'
    with pytest.raises(ValueError, match='endpoint'):
        validate_graph(graph, rows, outcomes, articles)


def test_old_assessments_are_archived_and_retired(context):
    db, question, rows, outcomes, articles, graph, originals = context
    db.save(EventOutcomeImpact, EventOutcomeImpact(id='oldimpact', event_id='old',
        outcome_event_id='outcome', question_id='q1', impact_direction='negative',
        impact_magnitude=0.9, confidence=0.9, reasoning='Old claim assessment'))
    db.save(CausalHypothesis, CausalHypothesis(id='oldedge', source_event_id='old',
        target_event_id='outcome', strength=0.9, confidence=0.9, reasoning='Old link',
        discovered_by_question_ids=['q1']))
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    assert db.get(EventOutcomeImpact, 'oldimpact') is None
    assert db.get(CausalHypothesis, 'oldedge') is None
    archive = db.get(DatasetRepairRecord, 'revision1_retirement')
    assert archive.before['impacts'][0]['id'] == 'oldimpact'
    assert archive.before['edges'][0]['id'] == 'oldedge'
    assert db.get_many(EventOutcomeImpact)[0].impact_direction.value == 'positive'


def test_shared_other_question_edge_is_not_deleted(context):
    db, question, rows, outcomes, articles, graph, originals = context
    db.save(CausalHypothesis, CausalHypothesis(id='shared', source_event_id='old',
        target_event_id='outcome', strength=0.5, confidence=0.5, reasoning='Shared link',
        discovered_by_question_ids=['q1', 'q2']))
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    assert db.get(CausalHypothesis, 'shared') is not None


def test_incremental_commit_preserves_event_and_replaces_its_old_assessment(context):
    db, question, rows, outcomes, articles, graph, originals = context
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    existing = db.get(Event, 'repaired_123')
    original_snapshot = existing.model_dump(mode='json')
    old_impact_id = db.get_many(EventOutcomeImpact)[0].id
    second_old = Event(id='old2', title='Second record', description='A second occurrence.',
                       event_type='milestone', domain='general')
    db.save(Event, second_old)
    rows['E02'] = deepcopy(rows['E01'])
    rows['E02'].update(candidate_id='candidate_456', original_events=[{'event_id': 'old2'}])
    graph.decisions.append(graph.decisions[0].model_copy(update={'alias': 'E02'}))
    graph.impacts.append(graph.impacts[0].model_copy(update={'event_alias': 'E02'}))
    originals = {key: db.get(Event, key).model_dump(mode='json') for key in ['old', 'old2']}
    question = db.get(Question, 'q1')
    record = commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals,
                          'revision2', existing_events={'E01': existing})
    assert record.applied
    assert db.get(Event, 'repaired_123').model_dump(mode='json') == original_snapshot
    assert db.get(Event, 'repaired_456') is not None
    assert db.get(EventOutcomeImpact, old_impact_id) is None
    assert len(db.get_many(EventOutcomeImpact)) == 2
    assert record.before['reassessed_impacts'][0]['id'] == old_impact_id
    assert db.get(DatasetRepairRecord, 'revision1') is not None


def test_incremental_hold_cannot_silently_remove_previously_accepted_event(context):
    db, question, rows, outcomes, articles, graph, originals = context
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    graph.decisions[0].action = 'hold'
    graph.impacts = []
    with pytest.raises(ValueError, match='preserve previously accepted'):
        commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes, articles, graph,
                     originals, 'revision2', existing_events={'E01': db.get(Event, 'repaired_123')})
    assert len(db.get_many(EventOutcomeImpact)) == 1
    assert db.get(DatasetRepairRecord, 'revision2') is None


def test_explicit_retirement_archives_node_and_assessments(context):
    db, question, rows, outcomes, articles, graph, originals = context
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    existing = db.get(Event, 'repaired_123')
    old_impact = db.get_many(EventOutcomeImpact)[0]
    graph.decisions[0].action = 'hold'
    graph.decisions[0].reason = 'Date is ambiguous on reassessment.'
    graph.impacts = []
    record = commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes,
                          articles, graph, originals, 'revision2',
                          existing_events={'E01': existing}, allow_retirement=True)
    assert record.applied
    assert record.after['event_ids'] == {}
    assert record.after['retired_event_ids'] == {'E01': existing.id}
    assert record.before['existing_replacements'][0] == existing.model_dump(mode='json')
    assert record.before['reassessed_impacts'][0]['id'] == old_impact.id
    assert db.get(Event, existing.id).description == existing.description
    assert db.get(Event, existing.id).metadata['replacement_retired_revision_id'] == 'revision2'
    assert db.get(Question, 'q1').related_event_ids == []
    assert db.get_many(EventOutcomeImpact) == []
    assert db.get(DatasetRepairRecord, 'revision1').applied
    again = commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph,
                         originals, 'revision2', allow_retirement=True)
    assert again.id == record.id


def test_explicit_retirement_still_validates_graph(context):
    db, question, rows, outcomes, articles, graph, originals = context
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    graph.decisions[0].action = 'hold'
    with pytest.raises(ValueError, match='impact endpoint'):
        commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes, articles,
                     graph, originals, 'revision2',
                     existing_events={'E01': db.get(Event, 'repaired_123')},
                     allow_retirement=True)
    assert db.get(DatasetRepairRecord, 'revision2') is None
    assert len(db.get_many(EventOutcomeImpact)) == 1


def test_duplicate_retirement_preserves_lineage_on_surviving_node(context):
    db, question, rows, outcomes, articles, graph, originals = context
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    prior_event = db.get(Event, 'repaired_123')
    rows['E02'] = deepcopy(rows['E01'])
    rows['E02']['candidate_id'] = 'candidate_456'
    graph.decisions.append(graph.decisions[0].model_copy(update={'alias': 'E02'}))
    graph.decisions[0].action = 'duplicate'
    graph.decisions[0].duplicate_of = 'E02'
    graph.impacts[0].event_alias = 'E02'
    originals = {'old': db.get(Event, 'old').model_dump(mode='json')}
    record = commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes,
                          articles, graph, originals, 'revision2',
                          existing_events={'E01': prior_event}, allow_retirement=True)
    assert record.after['retired_event_ids'] == {'E01': 'repaired_123'}
    assert db.get(Question, 'q1').related_event_ids == ['repaired_456']
    assert db.get(Event, 'old').metadata['superseded_by_event_ids'] == ['repaired_456']
    assert db.get(Event, 'repaired_123').metadata['superseded_by_event_ids'] == ['repaired_456']
    assert all(item.event_id == 'repaired_456' for item in db.get_many(EventOutcomeImpact))


def test_retired_node_cannot_be_silently_reaccepted(context):
    db, question, rows, outcomes, articles, graph, originals = context
    accepted_graph = graph.model_copy(deep=True)
    commit_graph(db, 'v2.0', question, rows, outcomes, articles, graph, originals, 'revision1')
    graph.decisions[0].action = 'hold'
    graph.impacts = []
    commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes,
                 articles, graph, originals, 'revision2',
                 existing_events={'E01': db.get(Event, 'repaired_123')}, allow_retirement=True)
    with pytest.raises(ValueError, match='explicit revalidation'):
        commit_graph(db, 'v2.0', db.get(Question, 'q1'), rows, outcomes,
                     articles, accepted_graph, originals, 'revision3',
                     existing_events={'E01': db.get(Event, 'repaired_123')}, allow_retirement=True)


def test_conservative_subset_holds_missing_assessment_without_changing_source_verdict(context):
    _, _, rows, outcomes, articles, graph, _ = context
    graph.impacts[0].outcome_alias = 'unknown'
    repaired, changes = conservative_assessment_subset(graph, outcomes)
    assert repaired.decisions[0].action == 'hold'
    assert repaired.decisions[0].source_supported
    assert graph.decisions[0].action == 'accept'
    assert repaired.impacts == []
    assert len(changes) == 2
    validate_graph(repaired, rows, outcomes, articles)
    assert repaired.decisions[0].quotes == graph.decisions[0].quotes


def test_conservative_subset_does_not_choose_between_conflicting_scores(context):
    _, _, rows, outcomes, articles, graph, _ = context
    graph.impacts.append(graph.impacts[0].model_copy(update={'magnitude': 0.1}))
    repaired, changes = conservative_assessment_subset(graph, outcomes)
    assert repaired.decisions[0].action == 'hold'
    assert repaired.impacts == []
    assert changes[0]['action'] == 'discard_conflicting_impacts'
    validate_graph(repaired, rows, outcomes, articles)


def test_conservative_subset_deduplicates_only_identical_assessments(context):
    _, _, rows, outcomes, articles, graph, _ = context
    graph.impacts.append(graph.impacts[0].model_copy(deep=True))
    repaired, changes = conservative_assessment_subset(graph, outcomes)
    assert repaired.decisions[0].action == 'accept'
    assert len(repaired.impacts) == 1
    validate_graph(repaired, rows, outcomes, articles)
