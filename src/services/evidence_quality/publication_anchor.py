"""Conservative publication-day evidence from preserved, pre-cleanup snapshots."""

import hashlib
import json
import re
from datetime import datetime
from typing import Dict, List, Optional

from src.services.publication_date_service import extract_observed_publication_date, publication_header_dates
from src.services.evidence_quality.article_normalizer import ArticleNormalizer

POLICY = "publication-anchor-v4-bounded-header-layouts"
_DATE = re.compile(
    r"^(?P<date>(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    r"\.?\s+\d{1,2},\s+\d{4})(?:\s*(?:,?\s+at\s+.*|[|].*))?$",
    re.IGNORECASE,
)


def observed_anchors(content: str) -> List[Dict[str, str]]:
    """Ignore bare body dates and modified dates; retain the source quotation."""
    # Stored crawler JSON contains escaped newlines; inspect its text payload,
    # never synthetic wrapper timestamps, while retaining the original hash.
    normalized = ArticleNormalizer().normalize(content).normalized_content
    lines = normalized[:8000].splitlines()
    anchors = []
    for value, quote in publication_header_dates(normalized):
        observed = extract_observed_publication_date('Published: ' + value)
        if observed is not None:
            anchors.append({'day': observed.value.date().isoformat(), 'quote': quote})
    for index, line in enumerate(lines):
        observed = extract_observed_publication_date(line)
        quote = line
        if observed is None and index < 35:
            # A date immediately after a byline is a publication header, not a
            # date somewhere in the article. Only separators may intervene.
            match = _DATE.fullmatch(line.strip())
            if match:
                previous = index - 1
                while previous >= 0 and lines[previous].strip() in {"", "|"}:
                    previous -= 1
                if previous >= 0 and re.match(r"^By\s+\S", lines[previous]):
                    observed = extract_observed_publication_date(
                        "Published: " + match.group("date")
                    )
                    quote = "\n".join(lines[previous:index + 1])
        if observed is not None:
            anchors.append({"day": observed.value.date().isoformat(), "quote": quote})
    return anchors


def audit_anchor(content: str, published_date: Optional[str]) -> dict:
    anchors = observed_anchors(content)
    days = {item["day"] for item in anchors}
    try:
        stored_day = datetime.fromisoformat(published_date.replace("Z", "+00:00")).date().isoformat()
    except (ValueError, AttributeError):
        stored_day = None
    if not days:
        status = "unresolved_no_labeled_publication_header"
    elif len(days) > 1:
        status = "conflicting_publication_headers"
    elif stored_day not in days:
        delta = abs((datetime.fromisoformat(next(iter(days))) - datetime.fromisoformat(stored_day)).days) if stored_day else None
        status = ("adjacent_day_requires_timezone_review" if delta == 1
                  else "stored_date_disagrees_with_header")
    else:
        status = "corroborated_by_raw_header"
    return {"status": status, "stored_day": stored_day, "anchors": anchors,
            "raw_sha256": hashlib.sha256(content.encode()).hexdigest()}


def article_anchor_is_verified(article) -> bool:
    """Stricter than coverage metadata: storage/search/capture alone is no anchor."""
    explicit = article.metadata.get('publication_date_verified')
    if explicit is not None and explicit is not True:
        return False
    published = article.published_date.isoformat() if article.published_date else None
    result = audit_anchor(article.content, published)
    if result['status'] == 'corroborated_by_raw_header':
        return True
    if result['status'] != 'unresolved_no_labeled_publication_header' or not published:
        return False
    provenance = article.metadata.get('publication_date_provenance')
    observed = extract_observed_publication_date('', article.metadata.get('fetch_metadata', {}))
    if provenance == 'page_metadata' and observed is not None:
        return observed.value.date().isoformat() == result['stored_day']
    return provenance == 'manual' and explicit is True


def requires_anchor(row: dict) -> bool:
    return (row["event"].get("date_basis") == "relative_context"
            or row.get("model_verdict", {}).get("date_basis") == "relative_context")


def candidate_fingerprint(row: dict) -> str:
    payload = [POLICY, row["candidate_id"], row["event"], row["articles"],
               row.get("model_verdict"), row.get('article_databases', {})]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def anchor_hold(row: dict, audit: Optional[dict]) -> bool:
    """Fail closed on missing/stale audits without rewriting historical verdicts."""
    if not requires_anchor(row):
        return False
    return not (audit and audit.get("policy") == POLICY
                and audit.get("fingerprint") == candidate_fingerprint(row)
                and audit.get("status") == "publication_context_corroborated")
