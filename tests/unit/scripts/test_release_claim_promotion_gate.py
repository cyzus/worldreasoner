"""The claim-promotion gate opens only for events revalidation has cleared."""

from datetime import datetime, timezone

import pytest

from scripts.analysis.release_claim_promotion_gate import (
    GATE, RELEASED, plan, release,
)
from src.core.database import GenericDatabase
from src.domain.models import Event
from src.domain.models.dataset_quality import EventEvidenceVerification
from src.services.evidence_quality.event_eligibility import (
    VERIFIER_PROMPT_VERSION,
)


@pytest.fixture
def db(tmp_path):
    database = GenericDatabase(str(tmp_path / "staging.db"))
    database.create_table(Event)
    database.create_table(EventEvidenceVerification)
    return database


def add_event(db, event_id, gated=True):
    event = Event(id=event_id, title="An occurrence",
                  description="An occurrence was reported by the source.",
                  event_type="milestone", domain="general",
                  occurred_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
                  extracted_for_question_id="q1",
                  metadata={GATE: True} if gated else {})
    db.save(Event, event)
    return event


def add_verification(db, event_id, prompt_version=VERIFIER_PROMPT_VERSION):
    db.save(EventEvidenceVerification, EventEvidenceVerification(
        extraction_id="x_" + event_id, event_id=event_id, article_id="art_a",
        dataset_version="v2.0", support="full", date_validity="correct",
        entity_match="correct", action="accept", confidence=0.9,
        model="gemini/gemini-3.5-flash", prompt_version=prompt_version))


def test_a_gated_event_with_a_current_verification_is_released(db):
    add_event(db, "repaired_a")
    add_verification(db, "repaired_a")
    assert plan(db, "v2.0")["release"] == ["repaired_a"]


def test_a_gated_event_without_any_verification_stays_pinned(db):
    """The flag demands revalidation; absent one there is nothing to honour."""
    add_event(db, "repaired_a")
    split = plan(db, "v2.0")
    assert split["release"] == []
    assert split["still_pending"] == ["repaired_a"]


def test_a_verification_from_a_retired_prompt_does_not_release(db):
    """The policy would ignore that verdict, so it cannot satisfy the gate."""
    add_event(db, "repaired_a")
    add_verification(db, "repaired_a", prompt_version="event-evidence-verifier-v0")
    assert plan(db, "v2.0")["release"] == []


def test_an_ungated_event_is_left_alone(db):
    add_event(db, "evt_plain", gated=False)
    add_verification(db, "evt_plain")
    split = plan(db, "v2.0")
    assert split["release"] == [] and split["still_pending"] == []


def test_releasing_drops_the_flag_and_records_that_it_was_gated(db):
    add_event(db, "repaired_a")
    add_verification(db, "repaired_a")
    assert release(db, ["repaired_a"]) == 1
    metadata = db.get(Event, "repaired_a").metadata
    assert GATE not in metadata
    assert metadata[RELEASED] is True


def test_other_metadata_survives_the_release(db):
    event = add_event(db, "repaired_a")
    event.metadata = {**event.metadata, "model_verified": True}
    db.save(Event, event)
    add_verification(db, "repaired_a")
    release(db, ["repaired_a"])
    assert db.get(Event, "repaired_a").metadata["model_verified"] is True


def test_releasing_twice_is_a_no_op(db):
    add_event(db, "repaired_a")
    add_verification(db, "repaired_a")
    assert release(db, ["repaired_a"]) == 1
    assert release(db, ["repaired_a"]) == 0


def test_an_event_named_but_never_gated_is_not_written(db):
    add_event(db, "evt_plain", gated=False)
    assert release(db, ["evt_plain"]) == 0
    assert RELEASED not in db.get(Event, "evt_plain").metadata
