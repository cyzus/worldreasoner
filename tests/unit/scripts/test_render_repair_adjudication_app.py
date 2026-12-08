"""Payload and escaping for the offline adjudication page."""

import json

from scripts.analysis.render_repair_adjudication_app import (
    PAGE, build_payload, slim_candidate,
)
from tests.unit.scripts.test_build_repair_adjudication_worklist import candidate


def test_a_card_keeps_quotes_but_not_article_bodies():
    """Article text stays on disk so the page opens from a local file."""
    slim = slim_candidate(candidate("a"), {"art_a": "hash.html"})
    assert slim["quotes"][0]["text"] == "it happened"
    assert "content" not in json.dumps(slim)
    assert slim["articles"][0]["href"].endswith("hash.html")


def test_date_quotes_are_marked_so_the_page_can_separate_them():
    unit = candidate("a")
    unit["event"]["date_quotes"] = [{"article_id": "art_a", "text": "on Monday"}]
    marks = [quote["date"] for quote in slim_candidate(unit, {})["quotes"]]
    assert marks == [False, True]


def test_an_article_without_a_snapshot_has_no_link():
    assert slim_candidate(candidate("a"), {})["articles"][0]["href"] is None


def test_unquoted_articles_are_flagged_rather_than_dropped():
    unit = candidate("a")
    unit["articles"].append({"article_id": "art_z", "title": "Unused", "content": "t"})
    flags = [article["quoted"] for article in slim_candidate(unit, {})["articles"]]
    assert flags == [True, False]


def _payload(candidates, counts, target=5):
    only = {unit["candidate_id"] for unit in candidates}
    return build_payload(candidates, counts, {}, target, only)


def test_only_the_worklist_candidates_are_carried_over():
    payload = build_payload([candidate("a"), candidate("b")], {"q1": 4}, {}, 5, {"a"})
    assert sum(len(group) for group in payload["questions"][0]["groups"]) == 1


def test_a_question_the_pile_cannot_close_is_marked():
    """The reviewer should know before spending the reading on it."""
    payload = _payload([candidate("a")], {"q1": 0})
    assert payload["questions"][0]["closable"] is False
    assert payload["questions"][0]["gap"] == 5


def test_a_question_with_enough_cards_is_closable():
    payload = _payload([candidate("a"), candidate("b")], {"q1": 4})
    assert payload["questions"][0]["closable"] is True


def test_closable_questions_are_offered_before_unclosable_ones():
    wide = [candidate(f"w{i}", question="q_wide") for i in range(3)]
    for unit in wide:
        unit["context"] = dict(candidate("x")["context"], question="Wide?")
    narrow = candidate("n", question="q_narrow")
    payload = build_payload(wide + [narrow], {"q_wide": 4, "q_narrow": 0}, {}, 5,
                            {"w0", "w1", "w2", "n"})
    assert [unit["id"] for unit in payload["questions"]] == ["q_wide", "q_narrow"]


def test_a_shared_source_groups_candidates_without_merging_them():
    """One article can report two events; the page shows both under one header."""
    groups = _payload([candidate("a", ["b"], title="Garcia knocks Barrios down"),
                       candidate("b", ["a"], title="Garcia defeats Barrios")],
                      {"q1": 4})["questions"][0]["groups"]
    assert [len(restatement) for restatement in groups[0]] == [1, 1]


def test_restatements_of_one_event_share_a_set():
    groups = _payload([candidate("a", ["b"], title="The Senate passes the bill"),
                       candidate("b", ["a"], title="The Senate passes the bill")],
                      {"q1": 4})["questions"][0]["groups"]
    assert [len(restatement) for restatement in groups[0]] == [2]


def test_the_payload_reports_distinct_events_not_only_cards():
    payload = _payload([candidate("a", title="A bill passes"),
                        candidate("b", title="A bill passes")], {"q1": 4})
    assert payload["questions"][0]["cards"] == 2
    assert payload["questions"][0]["distinct"] == 1


def test_closability_is_judged_on_distinct_events():
    """Two restatements of one event cannot both fill a two-event gap."""
    payload = _payload([candidate("a", title="A bill passes"),
                        candidate("b", title="A bill passes")], {"q1": 3})
    assert payload["questions"][0]["gap"] == 2
    assert payload["questions"][0]["closable"] is False


def test_a_weekday_reaches_the_card_so_a_relative_quote_can_be_checked():
    slim = slim_candidate(candidate("a", day="2025-10-03"), {})
    assert slim["day"] == "2025-10-03 (Fri)"
    assert slim["replaces"][0]["date"].endswith("(Thu)")


def test_a_closing_script_tag_in_the_data_cannot_break_out_of_the_payload():
    """The payload sits in a script tag, so only </ can end it early."""
    unit = candidate("a", title="</script><img onerror=alert(1)>", claim="Plain.")
    payload = _payload([unit], {"q1": 4})
    body = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    page = PAGE.replace("__PAYLOAD__", body)
    assert "</script><img" not in page
    assert page.count("<\\/script>") == 1


def test_the_page_carries_its_own_styles_and_data():
    page = PAGE.replace("__PAYLOAD__", "{}")
    assert "__PAYLOAD__" not in page
    assert "<style>" in page and 'id="payload"' in page
    # Nothing is fetched, so the page works from a file:// path.
    assert "fetch(" not in page


def test_decisions_are_described_as_unsaved_until_exported():
    assert "until exported" in PAGE
