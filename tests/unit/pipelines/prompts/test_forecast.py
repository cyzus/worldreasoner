from types import SimpleNamespace

import pytest

from src.domain.models.question import QuestionType
from src.pipelines.prompts.forecast import _format_question_block


@pytest.mark.parametrize(
    ("question_type", "expected"),
    [
        (QuestionType.BINARY, "Submit prediction as true or false."),
        (QuestionType.MCQ, "Submit prediction as exactly one of the listed options."),
        (
            QuestionType.QUANTITY,
            "Submit prediction as a numeric value, not true/false or text.",
        ),
        (QuestionType.TIMEFRAME, "Submit prediction as a date or datetime."),
    ],
)
def test_format_question_block_states_required_answer_format(
    question_type: QuestionType,
    expected: str,
) -> None:
    question = SimpleNamespace(
        id="q1",
        question_text="What will happen by the resolution date?",
        question_type=question_type,
        options=["A", "B"] if question_type == QuestionType.MCQ else None,
        quantity_unit="USD" if question_type == QuestionType.QUANTITY else None,
    )

    prompt = _format_question_block(question)

    assert f"Required answer format: {expected}" in prompt
