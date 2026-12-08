"""Key-event confusion matrices (L2a) for the appendix.

Unit = one inventory event in one question. Key = in the model's top 5. Counts are
pooled over questions and over the two replicates (run vs run, rerun vs rerun).
Writes confusion.json and confusion.tex into the experiment dir.
"""

import itertools
import json
from typing import Dict, List, Tuple

from scripts.experiments.model_consistency.analyze import top_k
from scripts.experiments.model_consistency.common import EXPERIMENT_DIR, load_json, restrict

NAMES = {"gemini": "Gemini 3.1 Pro", "gpt54": "GPT-5.4", "dsflash": "DeepSeek V4 Flash"}
LABELS = [f"{m}{s}" for m in NAMES for s in ("", "_r2")]


def load(label: str, q: str):
    ref = load_json(EXPERIMENT_DIR / "runs" / label / f"{q}.json")["l2_reference"]
    if ref.get("status") != "ok":
        return None
    ids = [i["event_id"] for i in ref["impacts"]]
    return ids, set(top_k(ref["impacts"], 5))


def kappa(tp: int, fp: int, fn: int, tn: int) -> float:
    n = tp + fp + fn + tn
    po = (tp + tn) / n
    pe = ((tp + fp) * (tp + fn) + (fn + tn) * (fp + tn)) / n ** 2
    return (po - pe) / (1 - pe)


def main() -> None:
    qs = sorted(p.stem for p in (EXPERIMENT_DIR / "runs" / "gemini").glob("*.json"))
    qs = restrict(qs)
    cells: Dict[Tuple[str, str], List[int]] = {}
    votes = {0: [0, 0], 1: [0, 0], 2: [0, 0]}  # others' votes -> [gemini key, gemini not key]
    pairs = list(itertools.combinations(NAMES, 2)) + [(m, m) for m in NAMES]
    for q in qs:
        for suf in ("", "_r2"):
            data = {m: load(m + suf, q) for m in NAMES}
            rerun = {m: load(m + ("_r2" if not suf else ""), q) for m in NAMES}
            if any(v is None for v in data.values()) or any(v is None for v in rerun.values()):
                continue
            for a, b in pairs:
                other = data[b] if a != b else rerun[a]
                ids, ka = data[a]
                kb = other[1]
                c = cells.setdefault((a, b), [0, 0, 0, 0])
                for e in ids:
                    c[(0 if e in ka else 2) + (0 if e in kb else 1)] += 1  # tp, fp(a only), fn(b only), tn
            ids, kg = data["gemini"]
            for e in ids:
                v = (e in data["gpt54"][1]) + (e in data["dsflash"][1])
                votes[v][0 if e in kg else 1] += 1
    out = {"pairs": {}, "gemini_vs_others_votes": votes}
    tex = [r"\begin{tabular}{llrrrr}", r"\toprule",
           r"A & B & both key & A only & B only & neither \\", r"\midrule"]
    for (a, b), (tp, a_only_b, b_only_a, tn) in cells.items():
        # index: 0 -> a key & b key ; 1 -> a key only ; 2 -> b key only ; 3 -> neither
        k = kappa(tp, a_only_b, b_only_a, tn)
        label = f"{NAMES[a]} vs {NAMES[b]}" + (" (rerun)" if a == b else "")
        out["pairs"][label] = {"both": tp, "a_only": a_only_b, "b_only": b_only_a,
                               "neither": tn, "kappa": k}
        tex.append(rf"{NAMES[a]} & {NAMES[b]}{' (rerun)' if a == b else ''} & {tp} & {a_only_b} & {b_only_a} & {tn} \\")
    tex += [r"\bottomrule", r"\end{tabular}"]
    (EXPERIMENT_DIR / "confusion.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    (EXPERIMENT_DIR / "confusion.tex").write_text("\n".join(tex), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
