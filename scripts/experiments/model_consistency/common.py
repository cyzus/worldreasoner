"""Shared loading helpers for the cross-model evidence-pipeline consistency experiment."""

import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from src.core.database import GenericDatabase
from src.domain.models import Article, ArticleQualityRecord, Event, Question, QualityStatus
from src.domain.models.event import EventType
from src.services.evidence_quality.claim_repair import ClaimArticle
from src.services.evidence_quality.service import EvidenceQualityService

FREEZE_DIR = Path("data/versions/v2_1_annotation_20260928")
EXPERIMENT_DIR = Path("experiments/model_consistency")
USABLE_STATUSES = ("eligible", "eligible_repaired")


def _read_legacy_event_type(cls, value):  # type: ignore[no-untyped-def]
    """The frozen DB holds three legacy 'development' events (q_health_20260228_001).

    Read them as 'milestone' in this experiment only; the DB is not modified and
    the event type does not enter the extraction or impact prompts.
    """
    return cls.MILESTONE if value == "development" else None


EventType._missing_ = classmethod(_read_legacy_event_type)  # type: ignore[assignment]


def load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def question_articles(
    db: GenericDatabase, question_id: Optional[str] = None
) -> Dict[str, tuple]:
    """Map article id -> (Article, latest quality record) for eligible articles."""
    filters = {"collected_for_question_id": question_id} if question_id else None
    articles = {a.id: a for a in db.get_many(Article, filters=filters)}
    latest: Dict[str, ArticleQualityRecord] = {}
    for record in db.get_many(ArticleQualityRecord):
        if record.article_id not in articles:
            continue
        previous = latest.get(record.article_id)
        if previous is None or record.created_at > previous.created_at:
            latest[record.article_id] = record
    out = {}
    for aid, record in latest.items():
        if (
            record.status == QualityStatus.COMPLETE
            and record.clean_markdown
            and EvidenceQualityService.article_is_eligible_for_llm(record)
        ):
            out[aid] = (articles[aid], record)
    return out


def claim_articles(db: GenericDatabase, question_id: str) -> List[ClaimArticle]:
    rows = question_articles(db, question_id)
    return [
        ClaimArticle(
            article_id=aid,
            title=article.title,
            content=record.clean_markdown,
            published_date=(
                article.published_date.isoformat() if article.published_date else None
            ),
        )
        for aid, (article, record) in sorted(rows.items())
    ]


def reference_events(db: GenericDatabase, question_id: str) -> List[Event]:
    """Frozen usable, non-outcome events of a question (the shared L2 inventory)."""
    with sqlite3.connect(db.db_path) as conn:
        usable = {
            row[0]
            for row in conn.execute(
                "select event_id from event_metric_eligibility where question_id=? "
                "and status in (?, ?)",
                (question_id, *USABLE_STATUSES),
            )
        }
    return sorted(
        (
            e
            for e in db.get_many(Event, filters={"extracted_for_question_id": question_id})
            if e.id in usable and not e.is_outcome
        ),
        key=lambda e: e.id,
    )


def outcome_event(db: GenericDatabase, question_id: str) -> Optional[Event]:
    for e in db.get_many(Event, filters={"extracted_for_question_id": question_id}):
        if e.is_outcome and e.is_actual_outcome:
            return e
    return None


def load_question(db: GenericDatabase, question_id: str) -> Question:
    question = db.get(Question, question_id)
    if question is None:
        raise ValueError(f"Question {question_id} not found")
    return question


def restrict(question_ids: List[str]) -> List[str]:
    """With MC_CLEAN=1, keep questions where every one of the six runs proposed events."""
    import os

    if os.environ.get("MC_CLEAN") != "1":
        return question_ids
    labels = [p.name for p in (EXPERIMENT_DIR / "runs").iterdir() if p.is_dir()]
    keep = []
    for q in question_ids:
        if all(load_json(EXPERIMENT_DIR / "runs" / l / f"{q}.json")["l1"]["candidates"]
               for l in labels):
            keep.append(q)
    import random

    # Fixed-seed draw of 20 of the 22 qualifying questions (reported in appendix K).
    return sorted(random.Random(0).sample(keep, 20)) if len(keep) > 20 else keep
