"""The two data figures of Sec. 5 -> outputs/figures/*.pdf and outputs/figures.json.

  * vanilla_time_performance_start_w40.pdf: Vanilla rolling accuracy (window
    40) by question start time, unfiltered Vanilla run, 274 questions;
  * sliding_window.pdf: (a) SE Graph accuracy at Early/Mid/Late and Near-Res
    for three models on the 152-question subset (Mid and Near-Res from the
    7-day-gate run, Early/Late from eval_sliding_20261007; Real-Time is text
    only); (b) reliability of stated confidence for Vanilla and SE Graph, five
    models pooled over the binary questions of the subset (those with a Brier
    score). Confidence is recovered from Brier: p(true) = 1 - sqrt(Brier).

PDFs embed creation dates, so the check compares the plotted values in
figures.json rather than the files.
"""

import collections
import glob
import json
import sys
from datetime import datetime, timedelta

from common import EVAL, OUT, RERUN, ROOT, common_ids, load_rows, save, snapshot_db

sys.path.insert(0, str(ROOT / "scripts/benchmark"))
sys.path.insert(0, str(ROOT / "scripts/analysis"))
import plot_sliding_window as psw  # noqa: E402
import plot_vanilla_time_performance as pv  # noqa: E402

FIG = OUT / "figures"
VANILLA = {
    "gemini-3-flash": ("gemini/gemini-3-flash-preview", "Gemini 3 Flash", "2025-01-01"),
    "gemini-3.1-pro": ("gemini/gemini-3.1-pro-preview", "Gemini 3.1 Pro", "2025-01-01"),
    "deepseek-v4-flash": ("deepseek/deepseek-v4-flash", "DeepSeek V4 Flash", "2025-05-01"),
    "deepseek-v4-pro": ("deepseek/deepseek-v4-pro", "DeepSeek V4 Pro", "2025-05-01"),
    "gpt-4o": ("openai/gpt-4o-2024-11-20", "GPT-4o", "2023-10-01"),
}
SLIDING = [
    # Same legend order and colors as the vanilla figure.
    ("openrouter/deepseek/deepseek-v4-flash", "DeepSeek V4 Flash", "#FFBF79", "^"),
    ("gemini/gemini-3-flash-preview", "Gemini 3 Flash", "#72B7B2", "o"),
    ("gemini/gemini-3.1-pro-preview", "Gemini 3.1 Pro", "#4C78A8", "s"),
]


def latest_rows(d):
    return json.load(open(glob.glob(f"{d}/*latest.json")[0], encoding="utf-8"))["rows"]


def vanilla_figure():
    pv.MODEL_LABELS = {k: label for k, label, _ in VANILLA.values()}
    pv.MODEL_COLORS["gemini/gemini-3.1-pro-preview"] = "#4C78A8"
    pv.CUTOFF_ALIASES = {k: k for k in pv.MODEL_LABELS}
    pv.PROXY_CUTOFFS = {k: cut for k, _, cut in VANILLA.values()}
    # Start = where the forecast window opens: the estimated start time, or 30 days
    # before resolution when none was estimated (question_helpers fallback).
    start = {
        qid: s or (datetime.fromisoformat(res[:10]) - timedelta(days=30)).date().isoformat()
        for qid, s, res in snapshot_db().execute("select id, estimated_start_time, resolution_date from questions")
    }
    grouped = collections.defaultdict(list)
    for r in latest_rows(RERUN / "eval_vanilla_unfiltered_20261007"):
        m = next((v[0] for k, v in VANILLA.items() if k in r["model"]), None)
        d = pv.parse_date(start.get(r["question_id"]))
        if m and d and r["condition"] == "vanilla_llm":
            grouped[m].append(pv.ForecastPoint(r["question_id"], m, "", d, bool(r["is_correct"])))
    by_model = {m: pv.rolling_accuracy(ps, 40) for m, ps in sorted(grouped.items())}
    cut = pv.load_cutoff_dates(ROOT / "config/llm_cutoff_dates.json")
    pv.plot_curves(by_model, FIG / "vanilla_time_performance_start_w40.pdf", "estimated_start_time", 40, cut)
    return {pv.MODEL_LABELS[m]: {"n_dated": len(ps), "acc": 100 * sum(p.is_correct for p in ps) / len(ps)}
            for m, ps in sorted(grouped.items())}


def sliding_figure(common):
    gate7 = EVAL["gate7"]
    sources = [
        ("worldreasoner", "early", RERUN / "eval_sliding_20261007/early", "worldreasoner"),
        ("worldreasoner", "mid", gate7, "worldreasoner"),
        ("worldreasoner", "late", RERUN / "eval_sliding_20261007/late", "worldreasoner"),
        ("oracle", "mid", gate7, "oracle"),
        ("real_time", "real_time", gate7, "real_time"),
    ]
    keys = {m for m, *_ in SLIDING}
    res = collections.defaultdict(dict)
    for cond, slot, d, row_cond in sources:
        g = collections.defaultdict(list)
        for r in latest_rows(d):
            if r["condition"] == row_cond and r["question_id"] in common:
                # DS V4 Flash comes from several providers.
                m = "openrouter/deepseek/deepseek-v4-flash" if "deepseek-v4-flash" in r["model"] else r["model"]
                if m in keys:
                    g[m].append(r)
        for m, rs in g.items():
            res[m][(cond, slot)] = {"n": len(rs), "accuracy": sum(r["is_correct"] for r in rs) / len(rs), "brier": None}
    calib = calibration(common)
    draw_sliding(res, calib)
    names = {("worldreasoner", "early"): "early", ("worldreasoner", "mid"): "mid", ("worldreasoner", "late"): "late",
             ("oracle", "mid"): "near_res", ("real_time", "real_time"): "real_time"}
    out = {label: {names[k]: {"n": v["n"], "acc": 100 * v["accuracy"]} for k, v in res[m].items()}
           for m, label, *_ in SLIDING}
    return out, calib


CALIB_EDGES = [0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
CALIB_MIN_N = 20
CALIB_CONDS = [("vanilla_llm", "Vanilla", "#9AA0A6", "o"), ("worldreasoner", "SE Event", "#6A3D9A", "D")]


def calibration(common):
    """Per-condition Brier means and confidence bins on the binary subset questions."""
    rows = [r for r in load_rows("gate7") if r["question_id"] in common and r["brier_score"] is not None]
    out = {"n_questions": len({r["question_id"] for r in rows}), "brier": {}, "bins": {}, "ece": {}}
    for cond in sorted({r["condition"] for r in rows}):
        rs = [r for r in rows if r["condition"] == cond]
        out["brier"][cond] = sum(r["brier_score"] for r in rs) / len(rs)
        q = [1 - r["brier_score"] ** 0.5 for r in rs]  # probability on the true outcome
        conf = [max(x, 1 - x) for x in q]
        ok = [x > 0.5 for x in q]
        bins, ece = [], 0.0
        last = len(CALIB_EDGES) - 2
        for i, (lo, hi) in enumerate(zip(CALIB_EDGES, CALIB_EDGES[1:])):
            idx = [j for j, c in enumerate(conf) if lo <= c < hi or (i == last and c == hi)]
            if not idx:
                continue
            mc = sum(conf[j] for j in idx) / len(idx)
            acc = sum(ok[j] for j in idx) / len(idx)
            ece += len(idx) / len(rs) * abs(mc - acc)
            bins.append({"lo": lo, "n": len(idx), "conf": 100 * mc, "acc": 100 * acc})
        out["bins"][cond], out["ece"][cond] = bins, ece
    return out


def draw_sliding(res, calib):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    darker = {"#72B7B2": "#228579", "#FFBF79": "#C47A22"}
    with plt.rc_context({"font.size": 7, "pdf.fonttype": 42, "ps.fonttype": 42}):
        fig, (a, b) = plt.subplots(1, 2, figsize=(3.4, 1.85), gridspec_kw=dict(wspace=0.42))
        for key, label, color, marker in SLIDING:
            pts = [(x, 100 * res[key][(c, s)]["accuracy"]) for x, _l, c, s in psw.POINTS
                   if c != "real_time" and (c, s) in res[key]]
            a.plot(*zip(*pts), color=darker.get(color, color), marker=marker, lw=1.3, ms=3.8, mec="white",
                   mew=0.4, label=label.replace("DeepSeek", "DS"))
        a.set_xticks([0, 1, 2, 3], ["Early", "Mid", "Late", "Near"])
        a.set_ylim(50, 75)
        a.set_ylabel("Accuracy (%)", labelpad=2)
        a.set_title("(a) Accuracy by date", fontsize=7, pad=3)
        for cond, label, color, marker in CALIB_CONDS:
            pts = [(x["conf"], x["acc"]) for x in calib["bins"][cond] if x["n"] >= CALIB_MIN_N]
            b.plot(*zip(*pts), color=color, marker=marker, lw=1.3, ms=3.8, mec="white", mew=0.4, label=label)
        b.plot([50, 100], [50, 100], ls="--", color="#B5BBC3", lw=0.8)
        b.set_xlim(50, 100)
        b.set_ylim(40, 100)
        b.set_xlabel("Stated confidence (%)", labelpad=1)
        b.set_ylabel("Correct (%)", labelpad=2)
        b.set_title("(b) Calibration", fontsize=7, pad=3)
        for ax in (a, b):
            ax.legend(frameon=False, fontsize=6.3, loc="upper left", handlelength=1.3, borderaxespad=0.1,
                      labelspacing=0.25)
            ax.tick_params(labelsize=6.5, length=0, pad=3)
            ax.grid(axis="y", color="#DFE3E8", lw=0.6)
            ax.spines[["top", "right"]].set_visible(False)
            ax.spines[["left", "bottom"]].set_color("#B5BBC3")
        fig.savefig(FIG / "sliding_window.pdf", bbox_inches="tight", metadata={"CreationDate": None, "ModDate": None})
        fig.savefig(FIG / "sliding_window.png", bbox_inches="tight", dpi=240)
        plt.close(fig)


CHROME = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def recovery_figure():
    """Two lanes (Causal Sim., SE Graph) split at the training cutoff and the forecast
    date. Drawn as SVG and printed to PDF with headless Chrome/Edge."""
    import os
    import subprocess

    rec = json.load(open(OUT / "knowable_events.json", encoding="utf-8"))["recall"]
    bins = ("background", "recent", "future")
    # (solid, tint for unseen cells, dark text on tint)
    amber = ("#D98E3A", "#FBEBD8", "#9A5A16")
    blue = ("#3E6FA8", "#DDE7F3", "#2B4F7A")
    line = "#B8323F"
    rows = [  # condition, label, subtitle, colors, first unseen bin
        ("Causal", "Event", "no retrieval", amber, 1),
        ("SE Graph", "SE Event", "with retrieval", blue, 2),
    ]
    vals = {c: [rec[c]["pooled"][b]["recall"] for b in bins] for c, *_ in rows}
    # Sized so that at column width (~219pt) body text prints at ~8pt.
    w, h, l0, l1 = 326, 162, 80, 298
    lw = (l1 - l0) / 3
    hatch = "".join(
        f'<pattern id="h{i}" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
        f'<rect width="5" height="5" fill="{tint}"/>'
        f'<line x1="0" y1="0" x2="0" y2="5" stroke="{solid}" stroke-opacity="0.35" stroke-width="1.4"/></pattern>'
        for i, (*_, (solid, tint, _d), _u) in enumerate(rows))
    s = ""
    for k, (c, label, sub, (solid, _t, dark), unseen) in enumerate(rows):
        top = 32 + k * 54
        s += (f'<text x="{l0 - 7}" y="{top + 20}" text-anchor="end" font-weight="bold" fill="#222">{label}</text>'
              f'<text x="{l0 - 7}" y="{top + 33}" text-anchor="end" font-size="9.5" fill="#666">{sub}</text>')
        for i, v in enumerate(vals[c]):
            hid = i >= unseen
            s += (f'<rect x="{l0 + i * lw + 3}" y="{top}" width="{lw - 6}" height="46" rx="3" '
                  f'fill="{f"url(#h{k})" if hid else solid}"/>'
                  f'<text x="{l0 + (i + .5) * lw}" y="{top + 29}" text-anchor="middle" font-size="16" '
                  f'font-weight="bold" fill="{dark if hid else "white"}">{v:.1f}</text>')
    for i, (a, b) in ((1, ("training", "cutoff")), (2, ("forecast", "date"))):
        x = l0 + i * lw
        s += (f'<line x1="{x}" x2="{x}" y1="26" y2="138" stroke="{line}" stroke-width="1.6" stroke-dasharray="4 3"/>'
              f'<text x="{x}" text-anchor="middle" fill="{line}" font-weight="bold">'
              f'<tspan x="{x}" y="10">{a}</tspan><tspan x="{x}" y="21">{b}</tspan></text>')
    # Every key event is dated on or before resolution, so resolution closes the last period.
    s += (f'<line x1="{l1}" x2="{l1}" y1="26" y2="138" stroke="#444" stroke-width="1.6"/>'
          f'<text text-anchor="middle" fill="#444" font-weight="bold"><tspan x="{l1}" y="10">resolution</tspan>'
          f'<tspan x="{l1}" y="21">date</tspan></text>')
    for i, (a, b) in enumerate([("before", "cutoff"), ("cutoff to", "forecast date"), ("forecast date", "to resolution")]):
        x = l0 + (i + .5) * lw
        s += (f'<text text-anchor="middle" fill="#444" font-size="9.5"><tspan x="{x}" y="149">{a}</tspan>'
              f'<tspan x="{x}" y="160">{b}</tspan></text>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
           f'font-family="Helvetica, Arial, sans-serif" font-size="11"><defs>{hatch}</defs>{s}</svg>')
    (FIG / "recovery_foresight.svg").write_text(svg, encoding="utf-8")
    page = FIG / "recovery_foresight.html"
    page.write_text(f'<!doctype html><meta charset="utf-8"><style>@page{{size:{w}px {h}px;margin:0}}'
                    f"html,body{{margin:0}}svg{{display:block}}</style>{svg}", encoding="utf-8")
    browser = next(p for p in CHROME if os.path.exists(p))
    subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={FIG / 'recovery_foresight.pdf'}", page.resolve().as_uri()],
                   check=True, capture_output=True)
    return {c: dict(zip(bins, v)) for c, v in vals.items()}


def main():
    FIG.mkdir(parents=True, exist_ok=True)
    sliding, calib = sliding_figure(common_ids(load_rows("gate7")))
    out = {"vanilla": vanilla_figure(), "sliding": sliding, "calibration": calib, "recovery": recovery_figure()}
    save("figures.json", out)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
