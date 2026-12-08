"""Grouping behaviour of the repair adjudication worklist."""

import json
import sqlite3

import pytest

from scripts.analysis.build_repair_adjudication_worklist import (
    clusters, distinct_events, duplicate_sets, eligible_counts,
    quoted_article_ids, render_question, restates, with_weekday,
)


def candidate(candidate_id, overlaps=(), title="An occurrence", day="2026-01-01",
              quotes=(("art_a", "it happened"),), question="q1", claim=None):
    return {
        "candidate_id": candidate_id,
        "question_id": question,
        "potential_overlap_ids": list(overlaps),
        "context": {"question": "Will it happen?",
                    "resolution_criteria": "An official announcement."},
        "event": {"title": title, "claim": claim or title + ".",
                  "occurrence_day": day,
                  "date_basis": "explicit_occurrence",
                  "quotes": [{"article_id": a, "text": t} for a, t in quotes],
                  "date_quotes": [], "relevance_reason": "direct"},
        "model_verdict": {"identity": "replacement", "relevance": "direct"},
        "original_events": [{"event_id": "evt_1",
                             "original": {"title": "Old", "description": "Old thing.",
                                          "occurred_date": "2026-01-01T00:00:00+00:00"}}],
        "articles": [{"article_id": "art_a", "title": "A", "content": "text"}],
    }


def test_candidates_naming_each_other_land_in_one_cluster():
    groups = clusters([candidate("a", ["b"]), candidate("b", ["a"]), candidate("c")])
    assert sorted(len(group) for group in groups) == [1, 2]


def test_a_one_way_overlap_still_groups_both():
    """Overlap is reported per candidate and is not always symmetric."""
    groups = clusters([candidate("a", ["b"]), candidate("b")])
    assert [len(group) for group in groups] == [2]


def test_overlap_is_transitive_so_a_chain_is_decided_together():
    groups = clusters([candidate("a", ["b"]), candidate("b", ["c"]), candidate("c")])
    assert [len(group) for group in groups] == [3]


def test_an_overlap_outside_this_question_is_ignored():
    """A sibling id absent from the page cannot be compared against."""
    groups = clusters([candidate("a", ["elsewhere"])])
    assert [len(group) for group in groups] == [1]


def test_largest_cluster_is_offered_first():
    groups = clusters([candidate("a"), candidate("b", ["c"]), candidate("c", ["b"])])
    assert len(groups[0]) == 2


def test_quoted_articles_are_read_from_both_quote_kinds():
    unit = candidate("a")
    unit["event"]["date_quotes"] = [{"article_id": "art_b", "text": "on Monday"}]
    assert quoted_article_ids(unit) == {"art_a", "art_b"}


def test_the_page_states_the_gap_not_just_the_card_count():
    page = render_question("q1", [candidate("a"), candidate("b")], current=4,
                           target=5, digest_of={})
    assert "needs 1 more to reach 5" in page
    assert "2 candidates available" in page


def test_a_satisfied_question_reports_no_remaining_gap():
    page = render_question("q1", [candidate("a")], current=7, target=5, digest_of={})
    assert "needs 0 more" in page


def test_retrieved_but_unquoted_articles_are_surfaced():
    """The original card dropped them, leaving no way to dispute the support."""
    unit = candidate("a")
    unit["articles"].append({"article_id": "art_z", "title": "Unused", "content": "t"})
    page = render_question("q1", [unit], current=4, target=5, digest_of={})
    assert "Also retrieved, not quoted (1)" in page
    assert "Unused" in page


def test_an_article_without_a_snapshot_is_named_rather_than_linked():
    page = render_question("q1", [candidate("a")], current=4, target=5, digest_of={})
    assert "(no snapshot on file)" in page


def test_the_page_carries_the_model_verdict_as_a_default_not_a_decision():
    page = render_question("q1", [candidate("a")], current=4, target=5, digest_of={})
    assert "Model identity: **replacement**" in page
    assert "`accept` / `reject` / `defer`" in page


def test_eligible_counts_read_only_the_latest_row_per_event(tmp_path):
    db = tmp_path / "staging.db"
    con = sqlite3.connect(db)
    con.execute("create table event_metric_eligibility (id integer primary key, "
                "event_id text, question_id text, status text, policy_version text, "
                "created_at text)")
    rows = [(1, "evt_1", "q1", "eligible", "event-eligibility-v1", "2026-01-01"),
            (2, "evt_1", "q1", "excluded_unverifiable", "event-eligibility-v1", "2026-02-01"),
            (3, "evt_2", "q1", "eligible_repaired", "event-eligibility-v1", "2026-01-01")]
    con.executemany("insert into event_metric_eligibility values (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    # evt_1 was later excluded, so only evt_2 still counts.
    assert eligible_counts(db) == {"q1": 1}


def test_eligible_counts_ignore_another_policy(tmp_path):
    db = tmp_path / "staging.db"
    con = sqlite3.connect(db)
    con.execute("create table event_metric_eligibility (id integer primary key, "
                "event_id text, question_id text, status text, policy_version text, "
                "created_at text)")
    con.execute("insert into event_metric_eligibility values "
                "(1,'evt_1','q1','eligible','some-other-policy','2026-01-01')")
    con.commit()
    con.close()
    assert eligible_counts(db) == {}


def test_one_article_reporting_two_events_is_not_a_duplicate():
    """The inventory flags overlap on a shared source; that is not duplication."""
    knockdown = candidate("a", ["b"], title="Garcia knocks down Barrios in Round 1")
    knockdown["event"]["claim"] = "Garcia put Barrios on the canvas in the first round."
    win = candidate("b", ["a"], title="Ryan Garcia defeats Mario Barrios")
    win["event"]["claim"] = "Garcia won the bout on a unanimous decision."
    assert restates(knockdown, win) is False
    assert [len(group) for group in clusters([knockdown, win])] == [2]
    assert [len(part) for part in duplicate_sets([knockdown, win])] == [1, 1]


def test_a_restatement_of_one_event_is_grouped():
    left = candidate("a", title="DOJ and State of Ohio sue OhioHealth Corporation")
    right = candidate("b", title="DOJ and State of Ohio sue OhioHealth")
    assert restates(left, right) is True
    assert [len(part) for part in duplicate_sets([left, right])] == [2]


def test_a_restatement_is_caught_through_the_claim_when_titles_differ():
    """Either field agreeing is enough; a retitled claim is still one event."""
    left = candidate("a", title="DOJ and State of Ohio sue OhioHealth Corporation",
                     claim="DOJ and State of Ohio sue OhioHealth Corporation.")
    right = candidate("b", title="Antitrust action filed in Columbus",
                      claim="DOJ and State of Ohio sue OhioHealth Corporation today.")
    assert restates(left, right) is True


def test_distinct_events_counts_an_occurrence_once():
    same = [candidate("a", title="The Senate passes the funding bill"),
            candidate("b", title="The Senate passes the funding bill")]
    other = candidate("c", title="The governor vetoes a housing measure")
    assert distinct_events(same + [other]) == 2


def test_a_weekday_is_shown_so_a_relative_date_quote_can_be_checked():
    assert with_weekday("2025-10-03") == "2025-10-03 (Fri)"
    assert with_weekday("2026-02-09T13:00:00+00:00") == "2026-02-09 (Mon)"


def test_an_unparsable_date_is_passed_through_untouched():
    assert with_weekday("") == ""
    assert with_weekday("sometime in March") == "sometime in March"
    assert with_weekday(None) == "None"


def test_the_page_separates_a_shared_source_from_a_restatement():
    left = candidate("a", ["b"], title="DOJ and Ohio sue OhioHealth Corporation")
    right = candidate("b", ["a"], title="DOJ and Ohio are suing OhioHealth Corporation",
                      claim="DOJ and Ohio sue OhioHealth Corporation.")
    other = candidate("c", ["a"], title="OhioHealth names a new chief executive")
    other["event"]["claim"] = "The hospital system appointed a new chief executive."
    page = render_question("q1", [left, right, other], current=4, target=5,
                           digest_of={})
    assert "Same source and day (3 candidates, 2 distinct occurrences)" in page
    assert "Restates one occurrence (2)" in page
