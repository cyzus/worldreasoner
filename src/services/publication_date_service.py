"""Deterministic extraction of observable article publication dates."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ObservedPublicationDate:
    """A publication timestamp and the observable source it came from."""

    value: datetime
    provenance: str


_MONTH_DATE = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)\.?\s+\d{1,2},\s+\d{4}"
)
_LABELED_DATE_PATTERN = re.compile(
    rf"(?im)^\s*(?:\*\*)?"
    rf"(?:for\s+immediate\s+release|published(?:\s+date)?|publication\s+date|"
    rf"date\s+published|posted(?:\s+on)?)"
    rf"(?:\*\*)?\s*:?\s*(?::\s*)?(?P<date>{_MONTH_DATE})\b"
)
_METADATA_KEYS = (
    "article:published_time",
    "datePublished",
    "date_published",
    "datepublished",
    "publication_date",
    "published_date",
    "publishedTime",
)
_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y")
_INLINE_BYLINE = re.compile(
    rf"^By\s+[^|\n]+\|\s*(?P<date>{_MONTH_DATE})\s*$", re.IGNORECASE
)
_HEADER_TIMESTAMP = re.compile(
    rf"^(?P<date>{_MONTH_DATE})\s+\d{{1,2}}:\d{{2}}\s+[AP]M\s+"
    r"(?:UTC|GMT|EST|EDT|ET|CST|CDT|MST|MDT|PST|PDT|PT)$", re.IGNORECASE
)


def publication_header_dates(content: str) -> List[Tuple[str, str]]:
    """Recognize bounded header layouts, never a date embedded in body prose.

    Values are calendar days only; a timezone abbreviation is not converted
    into an invented exact publication instant.
    """
    lines = (content or '')[:8000].splitlines()
    findings = []
    for index, line in enumerate(lines):
        match = _INLINE_BYLINE.fullmatch(line.strip())
        if match:
            findings.append((match.group('date'), line))
        if not line.startswith('# '):
            continue
        # Headline, optional category link, then timestamp before any body text.
        header = [(i, value.strip()) for i, value in enumerate(lines[index + 1:index + 9], index + 1) if value.strip()]
        if header and re.fullmatch(r'\[[^\]\n]+\]\(https?://[^\s)]+\)', header[0][1]):
            header = header[1:]
        if header:
            stamp = _HEADER_TIMESTAMP.fullmatch(header[0][1])
            if stamp:
                findings.append((stamp.group('date'), '\n'.join(lines[index:header[0][0] + 1])))
    return findings


def extract_observed_publication_date(
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[ObservedPublicationDate]:
    """Extract only an explicitly identified article publication date.

    Free-floating dates are deliberately ignored because they may describe the
    underlying event rather than publication of the article.
    """
    metadata_value = _metadata_publication_date(metadata or {})
    if metadata_value is not None:
        return ObservedPublicationDate(metadata_value, "page_metadata")

    match = _LABELED_DATE_PATTERN.search((content or "")[:8_000])
    if match is None:
        header_dates = publication_header_dates(content)
        days = {_parse_date(value) for value, _ in header_dates} - {None}
        if len(days) != 1:
            return None
        return ObservedPublicationDate(next(iter(days)), 'content_publication_header')
    parsed = _parse_date(match.group("date"))
    if parsed is None:
        return None
    return ObservedPublicationDate(parsed, "content_labeled_date")


def _metadata_publication_date(metadata: Dict[str, Any]) -> Optional[datetime]:
    for key in _METADATA_KEYS:
        value = metadata.get(key)
        if isinstance(value, str):
            parsed = _parse_date(value)
            if parsed is not None:
                return parsed
    return None


def _parse_date(value: str) -> Optional[datetime]:
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    without_period = normalized.replace(".", "")
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(without_period, date_format).replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            continue
    return None
