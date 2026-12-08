import sys, pathlib, datetime as dt
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts" / "benchmark"))
import evaluate_reasoning_graphs as m

CUT = dt.datetime(2026, 6, 1)

PAST = ["central bank raises interest rates sharply",
        "regulator opens antitrust investigation into retailer",
        "hurricane damages coastal refinery capacity"]
FUTURE = ["parliament ratifies revised immigration treaty",
          "chipmaker announces record quarterly dividend",
          "athlete wins championship in overtime final"]


def ev(i, text, month, day):
    return m.EventNode(id=i, question_id="q", title=text, description=text,
                       occurred_date=dt.datetime(2026, month, day),
                       article_ids=[], is_outcome=False)


before = [ev(f"b{i}", t, 3, i + 1) for i, t in enumerate(PAST)]
after = [ev(f"a{i}", t, 9, i + 1) for i, t in enumerate(FUTURE)]
import dataclasses
after[2] = dataclasses.replace(after[2], is_outcome=True)  # resolution event: must leave the non-outcome subset
hind = before + after

impact = m.ImpactScores(key_scores={e.id: 0.9 for e in hind}, primary_signed_scores={})

# The agent recovers exactly the three pre-cutoff events and nothing after.
forecast = [ev(f"f{i}", t, 3, i + 1) for i, t in enumerate(PAST)]

matches = m.greedy_event_matches(hind, forecast, 0.6, method="token", top_k=1, date_window_days=None)
matched_h = {hi for hi, _, _ in matches}
matched_f = {fi for _, fi, _ in matches}
print("matched hindsight ids:", sorted(hind[i].id for i in matched_h))

headline = m.key_event_metrics(
    hindsight_events=hind, forecast_events=forecast, matched_h=matched_h, matched_f=matched_f,
    impact_scores=impact, key_event_top_k=5, key_event_min_score=0.20, eligible_event_ids=None)
split = m.split_key_event_metrics(
    hindsight_events_all=hind, forecast_events=forecast, simulated_date=CUT,
    matched_f=matched_f, impact_scores=impact, key_event_top_k=5,
    key_event_min_score=0.20, eligible_event_ids=None,
    threshold=0.6, match_method="token", top_k=1, date_window_days=None)

sel = lambda d, p: {k: v for k, v in d.items() if k.startswith(p) and ("recall" in k or k.endswith("key_events"))}
print("headline      ", {k: v for k, v in headline.items() if "recall" in k or k == "key_events"})
print("retrospective ", sel(split, "retrospective"))
print("prospective   ", sel(split, "prospective"))
print()
ok = (split["retrospective_key_event_recall"] == 1.0
      and split["prospective_key_event_recall"] == 0.0
      # after[2] is is_outcome, and key_event_metrics excludes outcome events
      # from the key set, so only 2 of the 3 future events can be a key event
      and split["prospective_key_events"] == 2)
assert ok, "retrospective must be 1.0 and prospective 0.0"
print("PASS")
