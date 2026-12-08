"""Accuracy by question type with a random-guess baseline (App. E tab:type_baselines) -> outputs/type_baselines.json.

Random guessing scores 50% on binary questions and 1/k on a k-option MCQ.
Quantity answers must fall within 10% of the true value and timeframe answers
on the exact day, so a random guess there scores close to 0 and is counted as 0.
Accuracies average the five models on the 152-question subset.
"""

import json

from common import common_ids, load_rows, save, snapshot_db

TYPES = ["binary", "mcq", "quantity", "timeframe"]
CONDS = ["vanilla_llm", "search_enabled", "worldreasoner", "oracle"]


def main():
    rows = load_rows("gate7")
    common = common_ids(rows)
    meta = {
        r["id"]: (r["question_type"], r["options"], r["ground_truth"])
        for r in snapshot_db().execute("select id, question_type, options, ground_truth from questions")
    }

    def chance(qid):
        qtype, options, _ = meta[qid]
        if qtype == "binary":
            return 0.5
        if qtype == "mcq":
            return 1 / len(json.loads(options))
        return 0.0

    out = {"types": {}, "all": {}}
    for qtype in TYPES + ["all"]:
        ids = [q for q in common if qtype == "all" or meta[q][0] == qtype]
        res = {"n": len(ids), "random": sum(chance(q) for q in ids) / len(ids)}
        for cond in CONDS:
            rs = [r for r in rows if r["question_id"] in ids and r["condition"] == cond]
            res[cond] = sum(bool(r["is_correct"]) for r in rs) / len(rs)
        if qtype == "binary":
            # Always answering No: the stronger trivial baseline on binary questions.
            no = sum(str(meta[q][2]).strip('"').lower() in ("no", "false") for q in ids)
            res["always_no"] = no / len(ids)
        if qtype == "mcq":
            res["options_median"] = sorted(len(json.loads(meta[q][1])) for q in ids)[len(ids) // 2]
        (out["all"] if qtype == "all" else out["types"]).update({qtype: res} if qtype != "all" else res)
        print(qtype, {k: round(100 * v, 1) if isinstance(v, float) else v for k, v in res.items()})
    save("type_baselines.json", out)


if __name__ == "__main__":
    main()
