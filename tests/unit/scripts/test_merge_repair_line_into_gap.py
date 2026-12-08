"""Merging the repair line must not re-decide the gap line's own events."""

import sqlite3

import pytest

from scripts.analysis.merge_repair_line_into_gap import (
    cited_article_ids, merge, new_event_ids, relevant_repair_ids,
)

SCHEMA = """
create table events (id text primary key, article_ids text,
                     source_article_id text, title text);
create table articles (id text primary key, url text);
create table article_quality_records (id text primary key,
                                      article_id text, clean_markdown text);
create table dataset_repair_records (id text primary key, event_id text,
                                     after text, actor text, applied integer);
create table event_evidence_verifications (id text primary key, event_id text,
                                           action text);
"""


def make(path, rows=()):
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    for statement, values in rows:
        con.execute(statement, values)
    con.commit()
    con.close()
    return path


@pytest.fixture
def lines(tmp_path):
    """A gap line holding one event, and a repair line holding two."""
    gap = make(tmp_path / "gap.db", [
        ("insert into events values (?,?,?,?)",
         ("evt_old", '["art_old"]', "art_old", "Old")),
        ("insert into articles values (?,?)", ("art_old", "u")),
        ("insert into article_quality_records values (?,?,?)",
         ("aq_old", "art_old", "text")),
    ])
    repair = make(tmp_path / "repair.db", [
        ("insert into events values (?,?,?,?)",
         ("evt_old", '["art_old"]', "art_old", "Old")),
        ("insert into events values (?,?,?,?)",
         ("repaired_a", '["art_new"]', "art_new", "New")),
        ("insert into articles values (?,?)", ("art_old", "u")),
        ("insert into articles values (?,?)", ("art_new", "u")),
        ("insert into article_quality_records values (?,?,?)",
         ("aq_new", "art_new", "text")),
        ("insert into event_evidence_verifications values (?,?,?)",
         ("v1", "repaired_a", "accept")),
    ])
    return gap, repair


def attached(gap, repair):
    con = sqlite3.connect(str(gap), uri=True)
    con.execute("attach database ? as src",
                (repair.resolve().as_uri() + "?mode=ro",))
    return con


def test_only_the_events_the_gap_line_lacks_are_carried(lines):
    assert new_event_ids(attached(*lines)) == ["repaired_a"]


def test_an_article_the_carried_event_quotes_comes_with_it(lines):
    con = attached(*lines)
    assert cited_article_ids(con, ["repaired_a"]) == ["art_new"]


def test_an_article_the_gap_line_already_holds_is_not_recopied(lines):
    con = attached(*lines)
    assert "art_old" not in cited_article_ids(con, ["repaired_a", "evt_old"])


def test_a_repair_record_for_an_unrelated_event_is_left_behind(lines):
    """A terminal record overrides eligibility; this one is not ours to carry."""
    gap, repair = lines
    con = sqlite3.connect(str(repair))
    con.execute("insert into dataset_repair_records values (?,?,?,?,?)",
                ("r_other", "evt_old", '{"metric_status": "excluded_unverifiable"}',
                 "some-older-pass", 1))
    con.commit(); con.close()
    assert relevant_repair_ids(attached(gap, repair), ["repaired_a"]) == []


def test_a_record_for_a_carried_event_comes_across(lines):
    gap, repair = lines
    con = sqlite3.connect(str(repair))
    con.execute("insert into dataset_repair_records values (?,?,?,?,?)",
                ("r_mine", "repaired_a", "{}", "graph", 1))
    con.commit(); con.close()
    assert relevant_repair_ids(attached(gap, repair), ["repaired_a"]) == ["r_mine"]


def test_the_lineage_record_comes_across_though_it_names_an_original(lines):
    """Supersession is recorded against the old event id, not the new one."""
    gap, repair = lines
    con = sqlite3.connect(str(repair))
    con.execute("insert into dataset_repair_records values (?,?,?,?,?)",
                ("r_graph", "evt_old", '{"lineage": {"E01": ["evt_old"]}}', "graph", 1))
    con.commit(); con.close()
    assert relevant_repair_ids(attached(gap, repair), ["repaired_a"]) == ["r_graph"]


def test_the_reviewers_retirement_comes_across(lines):
    gap, repair = lines
    con = sqlite3.connect(str(repair))
    con.execute("insert into dataset_repair_records values (?,?,?,?,?)",
                ("r_retire", "repaired_z", "{}", "human-repair-adjudication-v1", 1))
    con.commit(); con.close()
    assert relevant_repair_ids(attached(gap, repair), ["repaired_a"]) == ["r_retire"]


def test_a_dry_run_writes_nothing(lines):
    gap, repair = lines
    summary = merge(gap, repair, apply=False)
    assert summary["events"] == 1 and "rows_written" not in summary
    con = sqlite3.connect(str(gap))
    assert con.execute("select count(*) from events").fetchone()[0] == 1


def test_applying_carries_the_event_its_article_and_its_verification(lines):
    gap, repair = lines
    merge(gap, repair, apply=True)
    con = sqlite3.connect(str(gap))
    assert con.execute("select count(*) from events").fetchone()[0] == 2
    assert con.execute("select count(*) from articles").fetchone()[0] == 2
    assert con.execute(
        "select count(*) from event_evidence_verifications").fetchone()[0] == 1


def test_the_carried_articles_clean_text_comes_with_them(lines):
    """The quality record is keyed by article_id; matching on id copies nothing,
    and an article without clean text is ineligible for every later pass."""
    gap, repair = lines
    merge(gap, repair, apply=True)
    con = sqlite3.connect(str(gap))
    assert con.execute("select clean_markdown from article_quality_records "
                       "where article_id = ?", ("art_new",)).fetchone() == ("text",)


def test_merging_twice_changes_nothing_the_second_time(lines):
    gap, repair = lines
    merge(gap, repair, apply=True)
    again = merge(gap, repair, apply=True)
    assert again["rows_written"] == {"articles": 0, "article_quality_records": 0,
                                     "events": 0, "dataset_repair_records": 0,
                                     "event_evidence_verifications": 0}
    con = sqlite3.connect(str(gap))
    assert con.execute("select count(*) from events").fetchone()[0] == 2
