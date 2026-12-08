"""Tests for the eval-snapshot publication-date fixes."""

import json
import sqlite3

import pytest

from scripts.analysis.build_eval_snapshot import UNUSABLE_DATE, fix_dates


@pytest.fixture
def conn():
    db = sqlite3.connect(":memory:")
    db.execute(
        "create table articles "
        "(id text, published_date text not null, url text, metadata text)"
    )
    yield db
    db.close()


def add(conn, aid, published, url="", **meta):
    conn.execute(
        "insert into articles values (?, ?, ?, ?)",
        (aid, published, url, json.dumps(meta)),
    )


def row(conn, aid):
    published, raw = conn.execute(
        "select published_date, metadata from articles where id=?", (aid,)
    ).fetchone()
    return published, json.loads(raw)


class TestFixDates:
    def test_should_clear_placeholder_and_keep_original(self, conn):
        add(
            conn, "a", "2025-03-30T00:00:00+00:00",
            publication_date_status="unknown",
            publication_date_provenance="assumed_resolution_missing_date",
        )
        fix_dates(conn)
        published, meta = row(conn, "a")
        assert published == UNUSABLE_DATE
        assert meta["snapshot_date_change"] == {
            "action": "cleared_placeholder",
            "original_published_date": "2025-03-30T00:00:00+00:00",
        }

    def test_should_clear_year_one_dates(self, conn):
        add(conn, "a", "0001-01-01T00:00:00+00:00", publication_date_provenance="page_metadata")
        fix_dates(conn)
        assert row(conn, "a")[0] == UNUSABLE_DATE

    def test_should_move_unprovenanced_date_to_end_of_url_day(self, conn):
        add(conn, "a", "2025-05-01T00:00:00+00:00", url="https://x.com/2026/04/03/story")
        changes = fix_dates(conn)
        assert row(conn, "a")[0] == "2026-04-03T23:59:59+00:00"
        assert changes["publication_dates_corrected_from_url"] == {
            "corrected": 1, "moved_later": 1,
        }

    def test_should_keep_date_within_a_day_of_url(self, conn):
        add(conn, "a", "2026-04-02T20:00:00+00:00", url="https://x.com/2026/04/03/story")
        fix_dates(conn)
        assert row(conn, "a")[0] == "2026-04-02T20:00:00+00:00"

    def test_should_trust_page_metadata_over_url(self, conn):
        add(
            conn, "a", "2025-05-01T00:00:00+00:00", url="https://x.com/2026/04/03/story",
            publication_date_status="verified", publication_date_provenance="page_metadata",
        )
        fix_dates(conn)
        assert row(conn, "a")[0] == "2025-05-01T00:00:00+00:00"

    def test_should_be_idempotent(self, conn):
        add(conn, "a", "2025-05-01T00:00:00+00:00", url="https://x.com/2026/04/03/story")
        fix_dates(conn)
        assert fix_dates(conn)["publication_dates_corrected_from_url"]["corrected"] == 0
        assert row(conn, "a")[1]["snapshot_date_change"]["original_published_date"] == (
            "2025-05-01T00:00:00+00:00"
        )
