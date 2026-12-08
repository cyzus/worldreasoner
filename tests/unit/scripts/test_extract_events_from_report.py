"""Parsing rules for the stored construction report sections.

The report is model-written prose, so the parser must degrade predictably
rather than silently merging or inventing candidates.
"""

import pytest

from scripts.analysis.extract_events_from_report import (
    parse_inventory, parse_mapping, report_candidates, research_focus, section)

REPORT = """
## Executive Summary
Turnout rose sharply.

## Event Candidate Inventory
- E1: Italian athletes show unexpected strength in pre-Olympic qualifiers.
  - Date: 2025-12-10
  - Why it matters causally: Shifted expectations before the Games.
  - Source article IDs: [art_sports_20260406_013_cac5965b], [art_sports_20260317_005_e7786fe6]
- E2: Italy secures early clutch gold medals in short track speed skating.
  - Date: 2026-02-07 to 2026-02-14
  - Source article IDs: [art_sports_20260316_015_1720bbb6]

## Evidence Mapping Table
| Claim/Event | Article IDs | Date Support | Confidence (0-1) | Notes |
|---|---|---|---|---|
| Sliding event victories secure third place | [art_sports_20260315_007_f0cf3847] | 2026-02-20 | 0.95 | Confirms the outcome. |
| Italy secures early clutch gold medals in short track speed skating | [art_sports_20260316_015_1720bbb6] | 2026-02-08 | 0.9 | Restates E2. |

## Uncertainties And Alternative Paths
Weather could have changed the schedule.
"""


def test_section_returns_only_the_requested_body():
    assert section(REPORT, "Executive Summary") == "Turnout rose sharply."
    assert "Executive Summary" not in section(REPORT, "Event Candidate Inventory")


def test_missing_section_is_empty_not_an_error():
    assert section(REPORT, "Nonexistent Section") == ""
    assert section(None, "Event Candidate Inventory") == ""


def test_inventory_keeps_each_candidate_separate():
    candidates = parse_inventory(REPORT)
    assert [c["label"] for c in candidates] == ["E1", "E2"]
    assert candidates[0]["claim"].startswith("Italian athletes show")


def test_inventory_reads_date_rationale_and_articles():
    first = parse_inventory(REPORT)[0]
    assert first["date"] == "2025-12-10"
    assert first["rationale"] == "Shifted expectations before the Games."
    assert first["article_ids"] == ["art_sports_20260406_013_cac5965b",
                                    "art_sports_20260317_005_e7786fe6"]


def test_a_date_range_keeps_only_its_first_day():
    assert parse_inventory(REPORT)[1]["date"] == "2026-02-07"


def test_a_candidate_without_a_rationale_line_still_parses():
    assert parse_inventory(REPORT)[1]["rationale"] is None


def test_mapping_skips_header_and_rule_rows():
    rows = parse_mapping(REPORT)
    assert len(rows) == 2
    assert rows[0]["claim"] == "Sliding event victories secure third place"
    assert rows[0]["date"] == "2026-02-20"
    assert rows[0]["notes"] == "Confirms the outcome."


def test_merge_adds_mapping_only_claims_but_not_restatements():
    claims = [c["claim"] for c in report_candidates(REPORT)]
    # The inventory entry survives with its own wording; the mapping restatement
    # differs only by its missing period and must not become a second candidate.
    assert claims.count(
        "Italy secures early clutch gold medals in short track speed skating.") == 1
    assert "Sliding event victories secure third place" in claims
    assert len(claims) == 3


def test_a_report_without_the_two_sections_yields_no_candidates():
    assert report_candidates("## Executive Summary\nNothing else.") == []


def test_research_focus_marks_the_report_as_orientation_not_evidence():
    focus = research_focus(dict(candidates=parse_inventory(REPORT)))
    assert "never as factual evidence" in focus
    assert "reported date 2025-12-10" in focus


@pytest.mark.parametrize("text", ["", None, "   "])
def test_empty_reports_parse_without_raising(text):
    assert parse_inventory(text) == []
    assert parse_mapping(text) == []
