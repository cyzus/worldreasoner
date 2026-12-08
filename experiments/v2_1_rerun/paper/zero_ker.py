"""Share of forecasts that recover no key event, by correctness (Sec. 5 text, App. G tab:zero_ker)
-> outputs/zero_ker.json.

Among forecasts with a graph (KER defined) on the 152-question subset, the
share whose key-event recall is exactly zero, split by correctness, pooled and
per model, under the lexical matcher (gate7) and the semantic matcher (sem7).
"""

from common import MODELS, common_ids, load_rows, save

# Real-Time is left out: live search can return post-resolution reports, so its graphs are not comparable.
CONDS = ["structured_scenario", "worldreasoner", "oracle"]
KEY = "key_event_recall"


def share(rows):
    return {"n": len(rows), "zero": sum(r[KEY] == 0 for r in rows) / len(rows)}


def split(rows):
    return {"C": share([r for r in rows if r["is_correct"]]), "I": share([r for r in rows if not r["is_correct"]])}


def main():
    out = {}
    for run in ("gate7", "sem7"):
        rows = load_rows(run)
        common = common_ids(rows)
        out[run] = {}
        for cond in CONDS:
            rs = [r for r in rows if r["question_id"] in common and r["condition"] == cond and r.get(KEY) is not None]
            out[run][cond] = {"pooled": split(rs), **{m: split([r for r in rs if r["m"] == m]) for m in MODELS}}
    for cond in CONDS:
        cells = [out["gate7"][cond][k] for k in ("pooled", *MODELS)]
        print(f"{cond:20s} " + "  ".join(f"{100 * c['C']['zero']:.1f}/{100 * c['I']['zero']:.1f}" for c in cells))
    save("zero_ker.json", out)


if __name__ == "__main__":
    main()
