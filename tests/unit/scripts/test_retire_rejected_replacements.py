"""A reviewer's rejection has to survive the next freeze pass."""

from datetime import datetime, timezone

import pytest

from scripts.analysis.retire_rejected_replacements import (
    REASON, RETIRED_FLAG, event_id_for, plan, retire,
)
from src.core.database import GenericDatabase
from src.domain.models import Event
from src.domain.models.dataset_quality import (
    DatasetRepairRecord, MetricEligibilityStatus,
)


@pytest.fixture
def db(tmp_path):
    database = GenericDatabase(str(tmp_path / "staging.db"))
    database.create_table(Event)
    database.create_table(DatasetRepairRecord)
    return database


def add_event(db, event_id):
    db.save(Event, Event(
        id=event_id, title="An occurrence",
        description="An occurrence was reported by the source.",
        event_type="milestone", domain="general",
        occurred_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        extracted_for_question_id="q1", metadata={"model_verified": True}))


def test_a_candidate_id_maps_to_the_event_commit_graph_would_have_made():
    assert event_id_for("candidate_abc") == "repaired_abc"


def test_a_rejected_candidate_that_was_committed_is_retirable(db):
    add_event(db, "repaired_a")
    assert plan(db, {"candidate_a": "reject"})["retire"] == ["repaired_a"]


def test_a_rejected_candidate_never_committed_needs_no_work(db):
    split = plan(db, {"candidate_a": "reject"})
    assert split["retire"] == [] and split["never_committed"] == ["repaired_a"]


def test_an_accepted_candidate_is_not_touched(db):
    add_event(db, "repaired_a")
    split = plan(db, {"candidate_a": "accept"})
    assert split["retire"] == [] and split["never_committed"] == []


def test_retirement_writes_a_terminal_status_the_policy_will_honour(db):
    add_event(db, "repaired_a")
    assert retire(db, ["repaired_a"], "v2.0") == 1
    record = next(iter(db.get_many(DatasetRepairRecord)))
    assert record.applied is True
    assert record.event_id == "repaired_a"
    assert (record.after["metric_status"]
            == MetricEligibilityStatus.EXCLUDED_SEMANTIC_REVISION.value)
    assert record.after["reason_codes"] == [REASON]


def test_the_event_survives_so_the_rejection_stays_on_the_record(db):
    add_event(db, "repaired_a")
    retire(db, ["repaired_a"], "v2.0")
    event = db.get(Event, "repaired_a")
    assert event is not None
    assert event.metadata["model_verified"] is True
    assert event.metadata[RETIRED_FLAG]


def test_retiring_twice_writes_one_record(db):
    add_event(db, "repaired_a")
    assert retire(db, ["repaired_a"], "v2.0") == 1
    assert retire(db, ["repaired_a"], "v2.0") == 0
    assert len(list(db.get_many(DatasetRepairRecord))) == 1


def test_an_already_retired_event_is_reported_not_replanned(db):
    add_event(db, "repaired_a")
    retire(db, ["repaired_a"], "v2.0")
    split = plan(db, {"candidate_a": "reject"})
    assert split["retire"] == [] and split["already_retired"] == ["repaired_a"]
