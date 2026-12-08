"""Knowledge-cutoff probe (App. E, tab:cutoff_probe) -> outputs/cutoff_probe.json.

Aggregates the stored answers in experiments/cutoff_probe; no model calls.
Gemini and GPT-4o rows come from answers.jsonl; DS V4 rows from
answers_openrouter.jsonl (release weights). The deepseek/ official-API rows
in answers.jsonl are a newer checkpoint and are not used.
A hit is a stated month within one month of the verified event date.
"""

import collections
import json
import sys

from common import ROOT, canon, save

sys.path.insert(0, str(ROOT / "scripts/analysis"))
import probe_knowledge_cutoff as P  # noqa: E402

PROBE = ROOT / "experiments/cutoff_probe"
SOURCES = {
    "answers.jsonl": ["gemini/gemini-3-flash-preview", "gemini/gemini-3.1-pro-preview", "openai/gpt-4o-2024-11-20"],
    "answers_openrouter.jsonl": ["openrouter/deepseek/deepseek-v4-flash", "openrouter/deepseek/deepseek-v4-pro"],
}


def main():
    events = {e["event_id"]: e for e in json.loads((PROBE / "events.json").read_text(encoding="utf-8"))}
    cells = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0]))
    for name, models in SOURCES.items():
        for line in (PROBE / name).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            ev = events.get(row["event_id"])
            if row["model"] not in models or not ev:
                continue
            m = ev["occurred_date"][:7]
            q = f"{m[:4]}Q{(int(m[5:7]) - 1) // 3 + 1}"
            gap = P.month_gap(ev["occurred_date"], row["year_month"])
            c = cells[canon(row["model"])][q]
            c[0] += 1
            c[1] += gap is not None and gap <= 1
    out = {m: {q: {"n": n, "hit_pct": 100 * h / n} for q, (n, h) in sorted(qs.items())} for m, qs in cells.items()}
    save("cutoff_probe.json", {"n_events": len(events), "models": out})
    for m, qs in out.items():
        print(f"{m:15s}", " ".join(f"{q}:{v['hit_pct']:3.0f}({v['n']})" for q, v in qs.items()))


if __name__ == "__main__":
    main()
