import pytest

from src.domain.evaluation.metrics import (
    calculate_accuracy,
    calculate_brier_score,
    calculate_log_score,
)
from src.domain.models.question import QuestionType


@pytest.mark.parametrize(
    ("prediction", "ground_truth"),
    [
        (True, '"Yes"'),
        (False, '"No"'),
        ("true", '"Yes"'),
        ("false", '"No"'),
        ("Yes", True),
        ("No", False),
    ],
)
def test_binary_accuracy_normalizes_bool_and_json_yes_no(
    prediction,
    ground_truth,
):
    assert calculate_accuracy(prediction, ground_truth, QuestionType.BINARY) == 1.0


@pytest.mark.parametrize(
    ("prediction", "ground_truth", "expected"),
    [
        (True, '"Yes"', 0.0004),
        (False, '"No"', 0.0004),
        (True, '"No"', 0.9604),
        (False, '"Yes"', 0.9604),
    ],
)
def test_binary_brier_normalizes_ground_truth_strings(
    prediction,
    ground_truth,
    expected,
):
    assert (
        calculate_brier_score(prediction, ground_truth, 0.98, QuestionType.BINARY)
        == pytest.approx(expected)
    )


@pytest.mark.parametrize(
    ("prediction", "ground_truth"),
    [
        (True, '"Yes"'),
        (False, '"No"'),
    ],
)
def test_binary_log_score_uses_probability_of_actual_outcome(
    prediction,
    ground_truth,
):
    assert calculate_log_score(
        prediction,
        ground_truth,
        0.98,
        QuestionType.BINARY,
    ) == pytest.approx(-0.0202027)


def test_mcq_accuracy_normalizes_json_scalar_ground_truth():
    assert calculate_accuracy(
        "Duke",
        '"Duke"',
        QuestionType.MCQ,
    ) == 1.0


def test_binary_accuracy_maps_bool_to_named_two_option_market():
    options = ["Slovakia", "Finland"]

    assert (
        calculate_accuracy(
            False,
            '"Finland"',
            QuestionType.BINARY,
            options=options,
        )
        == 1.0
    )


def test_binary_scores_named_two_option_market_with_options():
    options = ["Garcia", "Barrios"]

    assert calculate_brier_score(
        True,
        '"Garcia"',
        0.98,
        QuestionType.BINARY,
        options=options,
    ) == pytest.approx(0.0004)
    assert calculate_log_score(
        True,
        '"Garcia"',
        0.98,
        QuestionType.BINARY,
        options=options,
    ) == pytest.approx(-0.0202027)


@pytest.mark.parametrize(
    ("prediction", "ground_truth"),
    [
        ('"2026-02-04"', '"2026-02-04T00:00:00Z"'),
        ("2025-11-15T12:30:00-05:00", '"2025-11-15"'),
        ("February 4, 2026", '"2026-02-04"'),
        ("4 Feb 2026", '"2026-02-04"'),
        ("q2  2024", '"Q2 2024"'),
    ],
)
def test_timeframe_accuracy_matches_same_day_across_formats(
    prediction,
    ground_truth,
):
    assert calculate_accuracy(
        prediction,
        ground_truth,
        QuestionType.TIMEFRAME,
    ) == 1.0


@pytest.mark.parametrize(
    ("prediction", "ground_truth"),
    [
        ('"2026-02-05"', '"2026-02-04T00:00:00Z"'),
        ("February 2026", '"2026-02-04"'),
        ("Never", '"2026-02-04"'),
        ("Q3 2024", '"Q2 2024"'),
    ],
)
def test_timeframe_accuracy_rejects_other_days_and_coarser_answers(
    prediction,
    ground_truth,
):
    assert calculate_accuracy(
        prediction,
        ground_truth,
        QuestionType.TIMEFRAME,
    ) == 0.0


@pytest.mark.parametrize(
    ("prediction", "expected"),
    [
        ({"lower": 95, "upper": 105}, 1.0),
        ({"lower": 0, "upper": 1000}, 0.0),
        ({"upper": 105}, 0.0),
        (104, 1.0),
        (120, 0.0),
    ],
)
def test_quantity_interval_is_scored_by_its_midpoint(prediction, expected):
    assert calculate_accuracy(prediction, 100, QuestionType.QUANTITY) == expected
