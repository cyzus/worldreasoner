"""Per-pair L2a top-k agreement among models, same-model reruns, and the frozen key events."""

import itertools
import random
from statistics import mean
from typing import Dict, List

from scripts.experiments.model_consistency.analyze import reference_key_ids, top_k
from scripts.experiments.model_consistency.common import restrict, EXPERIMENT_DIR, load_json

MODELS = ["gemini", "gpt54", "dsflash"]
K = 5


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b)


def ci(values: List[float]) -> str:
    rng = random.Random(0)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(5000))
    return f"[{means[125]:+.3f},{means[4874]:+.3f}]"


def main() -> None:
    data: Dict[str, Dict[str, dict]] = {
        label: {p.stem: load_json(p) for p in (EXPERIMENT_DIR / "runs" / label).glob("*.json")}
        for m in MODELS for label in (m, f"{m}_r2")}
    qs = sorted(set.intersection(*(set(d) for d in data.values())))
    qs = restrict(qs)
    keys = reference_key_ids(qs)
    qs = [q for q in qs if keys.get(q) and all(data[m][q]["l2_reference"]["impacts"] for m in data)]
    top = {m: {q: set(top_k(data[m][q]["l2_reference"]["impacts"], K)) for q in qs} for m in data}
    frozen = {q: set(keys[q]) for q in qs}
    print(f"questions={len(qs)}")
    noise = {m: [jaccard(top[m][q], top[f"{m}_r2"][q]) for q in qs] for m in MODELS}
    for m in MODELS:
        print(f"noise {m}: {mean(noise[m]):.3f}")
    for a, b in itertools.combinations(MODELS, 2):
        cross = [mean(jaccard(top[x][q], top[y][q])
                      for x in (a, f"{a}_r2") for y in (b, f"{b}_r2")) for q in qs]
        for m in (a, b):
            d = [c - n for c, n in zip(cross, noise[m])]
            print(f"cross {a}~{b}: {mean(cross):.3f}  minus {m} noise: {mean(d):+.3f} {ci(d)}")
    print("model top-5 vs frozen key events (Jaccard):")
    for m in MODELS:
        vs = [mean(jaccard(top[x][q], frozen[q]) for x in (m, f"{m}_r2")) for q in qs]
        d = [v - n for v, n in zip(vs, noise["gemini"])]
        print(f"  {m}~frozen: {mean(vs):.3f}  minus gemini noise: {mean(d):+.3f} {ci(d)}")
    for a, b in itertools.combinations(MODELS, 2):
        pass
    print("frozen vs mean of all six runs' top-5 overlap with each other (cross-model reference):")
    allcross = [mean(jaccard(top[x][q], top[y][q])
                     for a, b in itertools.combinations(MODELS, 2)
                     for x in (a, f"{a}_r2") for y in (b, f"{b}_r2")) for q in qs]
    print(f"  mean cross-model {mean(allcross):.3f}")


if __name__ == "__main__":
    main()
