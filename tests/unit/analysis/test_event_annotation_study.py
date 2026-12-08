from scripts.analysis.build_event_annotation_study import (
    select_unique_event_pairs,
)


def test_selection_is_deterministic_balanced_and_event_unique() -> None:
    rows = []
    for domain in ("politics", "science"):
        for action in ("accept", "reject"):
            for index in range(5):
                rows.append(
                    {
                        "item_id": f"{domain}-{action}-{index}::article-{index}",
                        "event_id": f"{domain}-{action}-{index}",
                        "question_id": f"question-{domain}-{action}-{index}",
                        "question_text": f"Will event {index} occur?",
                        "resolved_outcome": "Yes",
                        "domain": domain,
                        "automated_action": action,
                    }
                )
    rows.append(
        {
            "item_id": "politics-accept-0::second-source",
            "event_id": "politics-accept-0",
            "question_id": "question-politics-accept-0",
            "question_text": "Will event 0 occur?",
            "resolved_outcome": "Yes",
            "domain": "politics",
            "automated_action": "accept",
        }
    )

    first = select_unique_event_pairs(rows, 12, 17, set())
    second = select_unique_event_pairs(rows, 12, 17, set())

    assert [row["item_id"] for row in first] == [
        row["item_id"] for row in second
    ]
    assert len({row["event_id"] for row in first}) == 12
    strata = {
        (row["domain"], row["automated_action"]) for row in first
    }
    assert strata == {
        ("politics", "accept"),
        ("politics", "reject"),
        ("science", "accept"),
        ("science", "reject"),
    }


def test_selection_caps_questions_and_excludes_prior_events() -> None:
    rows = [
        {
            "item_id": f"event-{index}::article-{index}",
            "event_id": f"event-{index}",
            "question_id": "question-a" if index < 5 else f"question-{index}",
            "question_text": "Will the event occur?",
            "resolved_outcome": "Yes",
            "domain": "general",
            "automated_action": "accept",
        }
        for index in range(10)
    ]

    selected = select_unique_event_pairs(
        rows,
        limit=6,
        seed=3,
        excluded_item_ids={"event-6::pilot-article"},
        max_pairs_per_question=2,
    )

    assert sum(row["question_id"] == "question-a" for row in selected) <= 2
    assert "event-6" not in {row["event_id"] for row in selected}


def test_selection_enforces_polymarket_share() -> None:
    rows = []
    for source_group, question_source in (
        ("market", "Polymarket"),
        ("news", "News"),
    ):
        for domain in ("politics", "sports"):
            for index in range(10):
                rows.append(
                    {
                        "item_id": (
                            f"{source_group}-{domain}-{index}::article-{index}"
                        ),
                        "event_id": f"{source_group}-{domain}-{index}",
                        "question_id": (
                            f"question-{source_group}-{domain}-{index}"
                        ),
                        "question_text": "Will the event occur?",
                        "question_source": question_source,
                        "resolved_outcome": "Yes",
                        "domain": domain,
                        "automated_action": "accept",
                    }
                )

    selected = select_unique_event_pairs(
        rows,
        limit=20,
        seed=9,
        excluded_item_ids=set(),
        polymarket_share=0.5,
    )

    assert sum(row["question_source"] == "Polymarket" for row in selected) == 10
    assert sum(row["question_source"] == "News" for row in selected) == 10
    assert {row["domain"] for row in selected} == {"politics", "sports"}


def test_small_selection_is_not_biased_toward_alphabetical_domains() -> None:
    rows = []
    for domain in ("business", "climate", "culture", "finance", "health"):
        for action in ("accept", "reject"):
            rows.append(
                {
                    "item_id": f"{domain}-{action}::article",
                    "event_id": f"{domain}-{action}",
                    "question_id": f"question-{domain}-{action}",
                    "question_text": "Will the event occur?",
                    "resolved_outcome": "Yes",
                    "domain": domain,
                    "automated_action": action,
                }
            )

    selected = select_unique_event_pairs(rows, 5, 17, set())

    assert len({row["domain"] for row in selected}) >= 4
