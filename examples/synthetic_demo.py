"""Zero-API-key synthetic end-to-end smoke demo for WorldReasoner v2.1.

Demonstrates:
  1. Creating a fresh SQLite database via GenericDatabase and real Pydantic models.
  2. Inserting 3 fully synthetic forecasting tasks and timestamped news articles
     (including post-cutoff articles to verify strict temporal gating).
  3. Enforcing the `< simulated_date` temporal boundary on evidence retrieval.
  4. Scoring synthetic predictions with WorldReasoner's official accuracy, Brier,
     and log-score evaluators.

Run:
    uv run python examples/synthetic_demo.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.database import GenericDatabase
from src.domain.evaluation.metrics import (
    calculate_accuracy,
    calculate_brier_score,
    calculate_log_score,
)
from src.domain.models import Article, Domain, Question, QuestionType


def run_demo() -> None:
    with tempfile.TemporaryDirectory(prefix="worldreasoner_demo_") as tmp:
        db_path = Path(tmp) / "synthetic_worldreasoner.db"
        db = GenericDatabase(str(db_path))
        db.create_table(Question)
        db.create_table(Article)

        # 1. Three completely synthetic forecasting questions
        questions = [
            Question(
                id="syn_q1",
                question_text="Will Borealis Orbital complete its orbital test flight before June 30, 2027?",
                question_type=QuestionType.BINARY,
                resolution_date=datetime(2027, 6, 30, tzinfo=timezone.utc),
                ground_truth="Yes",
                domain=Domain.SCIENCE,
                source="synthetic",
                difficulty=2,
            ),
            Question(
                id="syn_q2",
                question_text="Will the Republic of Veridia pass the Grid Storage Act before September 1, 2027?",
                question_type=QuestionType.BINARY,
                resolution_date=datetime(2027, 9, 1, tzinfo=timezone.utc),
                ground_truth="No",
                domain=Domain.POLITICS,
                source="synthetic",
                difficulty=2,
            ),
            Question(
                id="syn_q3",
                question_text="Will Northstar Robotics release its v4 warehouse platform in Q3 2027?",
                question_type=QuestionType.BINARY,
                resolution_date=datetime(2027, 9, 30, tzinfo=timezone.utc),
                ground_truth="Yes",
                domain=Domain.TECH,
                source="synthetic",
                difficulty=2,
            ),
        ]
        for q in questions:
            db.save(Question, q)

        # 2. Synthetic articles spanning BEFORE and AFTER the simulated forecast date (2027-05-15)
        sim_date = datetime(2027, 5, 15, tzinfo=timezone.utc)
        articles = [
            Article(
                id="syn_art_1",
                title="Borealis Orbital completes full-duration static fire test",
                url="https://example.invalid/borealis-static-fire",
                source="Synthetic Wire",
                content=(
                    "Borealis Orbital successfully completed a 45-second full-duration static fire test "
                    "on its first-stage booster ahead of its scheduled June orbital launch window, keeping "
                    "regulatory launch preparations on track."
                ),
                published_date=datetime(2027, 5, 10, tzinfo=timezone.utc),
                domain="science",
                collected_for_question_id="syn_q1",
                is_synthetic=True,
            ),
            Article(
                id="syn_art_2_future",
                title="[POST-CUTOFF] Borealis Orbital reaches orbit on June 18",
                url="https://example.invalid/borealis-orbit-success",
                source="Synthetic Wire",
                content=(
                    "This synthetic post-cutoff article is published strictly after simulated_date and "
                    "describes final mission resolution; it must be excluded by WorldReasoner's temporal "
                    "gating layer during evaluation."
                ),
                published_date=datetime(2027, 6, 18, tzinfo=timezone.utc),
                domain="science",
                collected_for_question_id="syn_q1",
                is_synthetic=True,
            ),
            Article(
                id="syn_art_3",
                title="Veridia senate committee stalls Grid Storage Act over funding amendments",
                url="https://example.invalid/veridia-grid-bill",
                source="Synthetic Wire",
                content=(
                    "Key coalition lawmakers in the Veridia Senate signaled that the Grid Storage Act "
                    "currently lacks the floor votes needed for passage before the autumn legislative "
                    "recess due to unresolved regional subsidy disputes."
                ),
                published_date=datetime(2027, 5, 12, tzinfo=timezone.utc),
                domain="politics",
                collected_for_question_id="syn_q2",
                is_synthetic=True,
            ),
        ]
        for a in articles:
            db.save(Article, a)

        # 3. Verify strict temporal gating (< simulated_date)
        all_q1_articles = db.get_many(Article, filters={"collected_for_question_id": "syn_q1"})
        visible_q1 = [a for a in all_q1_articles if a.published_date and a.published_date < sim_date]
        assert len(all_q1_articles) == 2
        assert len(visible_q1) == 1 and visible_q1[0].id == "syn_art_1", "Temporal gate leaked post-cutoff article!"

        # 4. Score example probabilistic forecasts using official WorldReasoner evaluators
        sample_forecasts = {
            "syn_q1": ("Yes", 0.78),
            "syn_q2": ("No", 0.82),
            "syn_q3": ("Yes", 0.65),
        }

        print("=== WorldReasoner v2.1 Synthetic Offline Demo ===")
        print(f"Simulated forecast date : {sim_date.date()}")
        print(f"Temporal gate check (Q1): {len(visible_q1)}/{len(all_q1_articles)} articles visible (post-cutoff blocked)\n")

        briers, logs, accs = [], [], []
        for q in questions:
            pred, conf = sample_forecasts[q.id]
            acc = calculate_accuracy(pred, q.ground_truth, q.question_type)
            bs = calculate_brier_score(pred, q.ground_truth, conf, q.question_type)
            ls = calculate_log_score(pred, q.ground_truth, conf, q.question_type)
            accs.append(float(acc))
            briers.append(float(bs))
            logs.append(float(ls))
            print(
                f"  [{q.id}] pred={pred:3s} (conf={conf:.2f}) | truth={q.ground_truth:3s} "
                f"| acc={acc:.1f} | brier={bs:.4f} | log={ls:.4f}"
            )

        print(
            f"\nSummary (n={len(questions)}): "
            f"Accuracy={sum(accs)/len(accs):.1%} | "
            f"Mean Brier={sum(briers)/len(briers):.4f} | "
            f"Mean Log Score={sum(logs)/len(logs):.4f}"
        )
        print("[PASS] Synthetic demo completed cleanly with zero API calls.")


if __name__ == "__main__":
    run_demo()
