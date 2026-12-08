"""Classify why candidate events fail the quotation traceability check.

Each failed candidate is re-checked quote by quote against the exact articles the
model was shown, and every failing quote gets one category.
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Dict, List, Optional

from src.core.database import GenericDatabase
from src.services.evidence_quality.article_normalizer import (
    normalize_for_traceability, passage_is_traceable,
)
from scripts.experiments.model_consistency.common import (
    EXPERIMENT_DIR, FREEZE_DIR, claim_articles, load_json,
)

ELLIPSIS = re.compile(r"\.\.\.|…|\[\.\.\.\]|\[…\]")


def best_ratio(quote: str, text: str) -> float:
    """Best fuzzy similarity of the quote to any same-length window of the text."""
    if not quote or not text:
        return 0.0
    matcher = SequenceMatcher(None, quote, text, autojunk=False)
    longest = matcher.find_longest_match(0, len(quote), 0, len(text)).size
    return longest / len(quote)


def classify(quote: str, article_id: str, sources: Dict[str, str]) -> str:
    if article_id not in sources:
        return "unknown_article_id"
    norm = normalize_for_traceability(quote)
    if not norm:
        return "empty_after_normalizing"
    if ELLIPSIS.search(quote):
        parts = [normalize_for_traceability(p) for p in ELLIPSIS.split(quote)]
        parts = [p for p in parts if len(p) > 15]
        text = normalize_for_traceability(sources[article_id])
        if parts and all(p in text for p in parts):
            return "ellipsis_fragments_each_verbatim"
        return "ellipsis_fragments_altered"
    own = normalize_for_traceability(sources[article_id])
    others = [a for a, t in sources.items()
              if a != article_id and norm in normalize_for_traceability(t)]
    if others:
        return "verbatim_in_other_article"
    ratio = best_ratio(norm, own)
    if ratio >= 0.9:
        return "near_verbatim_minor_edit"
    if ratio >= 0.6:
        return "partial_overlap_paraphrase_or_splice"
    return "not_in_article"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=int, default=2)
    args = parser.parse_args()
    db = GenericDatabase(FREEZE_DIR / "worldreasoner.db")
    questions = [q["question_id"] for q in
                 load_json(EXPERIMENT_DIR / "questions.json")["questions"]]
    articles = {q: {a.article_id: a.content for a in claim_articles(db, q)}
                for q in questions}
    runs_dir = EXPERIMENT_DIR / "runs"
    out: Dict[str, object] = {}
    for label_dir in sorted(p for p in runs_dir.iterdir() if p.is_dir()):
        counts: Counter = Counter()
        cand_kinds: Counter = Counter()
        examples: Dict[str, List[dict]] = defaultdict(list)
        total_quotes = bad_quotes = 0
        for path in sorted(label_dir.glob("*.json")):
            run = load_json(path)
            sources = articles[run["question_id"]]
            for cand in run["l1"]["candidates"]:
                if cand["status"] != "failed":
                    continue
                event = cand["event"]
                kinds = set()
                if not event["quotes"]:
                    kinds.add("no_supporting_quote")
                for field in ("quotes", "date_quotes"):
                    for quote in event[field]:
                        total_quotes += 1
                        if passage_is_traceable(quote["text"],
                                                sources.get(quote["article_id"], "")):
                            continue
                        bad_quotes += 1
                        cat = classify(quote["text"], quote["article_id"], sources)
                        counts[f"{field}:{cat}"] += 1
                        kinds.add(cat)
                        if len(examples[cat]) < args.examples:
                            examples[cat].append({
                                "question_id": run["question_id"],
                                "quote": quote["text"][:240]})
                if event["occurrence_day"] is not None and (
                        not event["date_quotes"] or event["date_basis"] == "unknown"):
                    kinds.add("date_rule_known_day_without_date_quote_or_basis")
                if event["occurrence_day"] is None and event["date_basis"] != "unknown":
                    kinds.add("date_rule_unknown_day_with_known_basis")
                if not kinds:
                    kinds.add("none_found_on_recheck")
                cand_kinds[" + ".join(sorted(kinds))] += 1
        out[label_dir.name] = {
            "quotes_checked_in_failed_candidates": total_quotes,
            "quotes_failing": bad_quotes,
            "per_quote_category": counts.most_common(),
            "per_candidate_cause": cand_kinds.most_common(),
            "examples": examples,
        }
    path = EXPERIMENT_DIR / "quote_failure_diagnosis.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    for label, info in out.items():
        print(label, info["quotes_failing"], "/", info["quotes_checked_in_failed_candidates"])
        for k, v in info["per_candidate_cause"]:
            print("   cand", v, k)
        for k, v in info["per_quote_category"]:
            print("   quote", v, k)


if __name__ == "__main__":
    main()
