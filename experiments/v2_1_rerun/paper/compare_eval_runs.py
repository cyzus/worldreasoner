"""Compare a re-run of evaluate_reasoning_graphs.py with the stored paper run.

    python compare_eval_runs.py <rerun_dir> <run_name or stored run dir>

Rows are keyed by forecast id; every scored field must agree to 1e-9.
Timestamps and file names are ignored.
"""

import glob
import json
import math
import sys

from common import EVAL

SKIP = {"generated_at"}


def rows(d):
    j = json.load(open(glob.glob(f"{d}/*latest.json")[0], encoding="utf-8"))
    return {r["forecast_id"]: r for r in j["rows"]}, {k: v for k, v in j.items() if k != "rows"}


def same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) or (math.isnan(a) and math.isnan(b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def main(new_dir, name):
    new, new_meta = rows(new_dir)
    old, old_meta = rows(EVAL.get(name, name))
    diffs = [k for k in old_meta if k not in SKIP and k != "include_forecast_ids" and not same(old_meta[k], new_meta.get(k))]
    bad = {}
    for fid in sorted(old.keys() | new.keys()):
        a, b = old.get(fid), new.get(fid)
        if a is None or b is None:
            bad[fid] = "missing"
            continue
        for k in sorted(a.keys() | b.keys()):
            if not same(a.get(k), b.get(k)):
                bad.setdefault(fid, []).append(k)
    print(f"{name}: {len(old)} rows stored, {len(new)} re-run, {len(bad)} differ; metadata diffs {diffs}")
    for fid, ks in list(bad.items())[:5]:
        print("  ", fid, ks)
    return not bad


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1], sys.argv[2]) else 1)
