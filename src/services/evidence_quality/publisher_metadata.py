"""Read publication metadata only from an identity-matched article page."""

import json
import re
import unicodedata
from datetime import datetime
from typing import List

from bs4 import BeautifulSoup


def normalized_title(value: str) -> str:
    return re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", value).casefold()).strip()


def publication_metadata(html: str, title: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    expected = normalized_title(title)
    sites = {normalized_title(tag.get('content', '')) for tag in soup.select('meta[property="og:site_name"]')}

    def article_title(value):
        # Strip only an explicitly advertised publisher suffix, not arbitrary
        # missing headline words or differences in the described occurrence.
        parts = re.split(r'\s+(?:\||-|\u2013|\u2014)\s+', value)
        if len(parts) > 1 and normalized_title(parts[-1]) in sites - {''}:
            value = ' '.join(parts[:-1])
        return normalized_title(value)

    expected = article_title(title)
    findings: List[dict] = []
    og_titles = [tag.get("content", "") for tag in soup.select('meta[property="og:title"]')]
    identity = bool(expected) and any(article_title(t) == expected for t in og_titles)
    if identity:
        for tag in soup.find_all("meta"):
            key = tag.get("property") or tag.get("name")
            if key in {"article:published_time", "datePublished", "date_published"}:
                findings.append({"field": key, "value": tag.get("content", "")})

    def walk(value):
        nonlocal identity
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            types = value.get("@type", [])
            types = [types] if isinstance(types, str) else types
            types = [item for item in types if isinstance(item, str)] if isinstance(types, list) else []
            headline = value.get("headline")
            if (isinstance(types, list) and {"Article", "NewsArticle", "ReportageNewsArticle"}.intersection(types)
                    and isinstance(headline, str) and expected and article_title(headline) == expected):
                identity = True
                if isinstance(value.get("datePublished"), str):
                    findings.append({"field": "Article.datePublished", "value": value["datePublished"]})
            if "@graph" in value:
                walk(value["@graph"])

    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(tag.string or tag.get_text()))
        except (ValueError, RecursionError):
            continue
    parsed = []
    for finding in findings:
        if not isinstance(finding['value'], str):
            continue
        try:
            stamp = datetime.fromisoformat(finding["value"].replace("Z", "+00:00"))
        except ValueError:
            continue
        parsed.append({**finding, "day": stamp.date().isoformat()})
    days = {item["day"] for item in parsed}
    status = ("identity_mismatch" if not identity else
              "missing_publication_metadata" if not days else
              "conflicting_publication_metadata" if len(days) > 1 else
              "observed_publication_metadata")
    return {"status": status, "identity_matched": identity, "observations": parsed}
