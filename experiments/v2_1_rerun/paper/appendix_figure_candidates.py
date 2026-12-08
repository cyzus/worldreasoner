"""Render the four appendix figures from saved paper aggregates.

Run from the repository root. No model calls or manuscript edits.
Outputs: vector PDF, PNG, plotted-data JSON, and optional LaTeX figure blocks.
"""

import argparse
import json
import shutil
from pathlib import Path
from statistics import mean
from typing import Any, Dict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

MODELS = ["Gemini 3 Flash", "Gemini 3.1 Pro", "DS V4 Flash", "DS V4 Pro", "GPT-4o"]
OUT = Path(__file__).resolve().parent / "outputs"

DEST = OUT / "figure_candidates"
COLORS = {"Event": "#D98E3A", "SE Event": "#3E6FA8", "Near-Res.": "#328F88", "Real-Time": "#7B7B86"}
CONDITIONS = {"structured_scenario": "Event", "worldreasoner": "SE Event", "oracle": "Near-Res.", "real_time": "Real-Time"}
CAPTIONS = {}
DATA = {}


def read(name: str) -> Dict[str, Any]:
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def style(ax: Any, grid: str = "x") -> None:
    ax.spines[["top", "right"]].set_visible(False)
    for spine in ax.spines.values():
        spine.set_color("#C8CDD3")
    ax.tick_params(length=3, color="#A0A6AD")
    ax.set_axisbelow(True)
    ax.grid(axis=grid, color="#E7EAEE", linewidth=0.6)


def save(fig: Any, name: str, caption: str, data: Any) -> None:
    fig.savefig(DEST / f"{name}.pdf", bbox_inches="tight", pad_inches=0.06,
                metadata={"CreationDate": None, "ModDate": None})
    fig.savefig(DEST / f"{name}.png", dpi=220, bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)
    CAPTIONS[name] = caption
    DATA[name] = data


def recovery() -> None:
    data = read("knowable_events.json")["recall"]
    names = MODELS + ["pooled"]
    fig, axs = plt.subplots(1, 3, figsize=(7.1, 3.5), sharey=True)
    fig.subplots_adjust(left=0.18, right=0.98, bottom=0.18, top=0.70, wspace=0.22)
    for i, (ax, key, title) in enumerate(zip(axs, ["background", "recent", "future"],
            ["(a) Before/on cutoff", "(b) Cutoff to forecast", "(c) On/after forecast"])):
        style(ax)
        ax.axhspan(4.5, 5.5, color="#F0F3F6", zorder=0)
        for j, (cond, label) in enumerate([("Causal", "Event"), ("SE Graph", "SE Event")]):
            unseen = i >= (1 if j == 0 else 2)
            for y, model in enumerate(names):
                value = data[cond][model][key]["recall"]
                yy = y + (-0.16 if j == 0 else 0.16)
                ax.plot(value, yy, "o", color=COLORS[label], markersize=4.5,
                        markerfacecolor="white" if unseen else COLORS[label])
                ax.annotate(f"{value:.1f}", (value, yy), xytext=(5, 0),
                            textcoords="offset points", va="center", fontsize=7, color=COLORS[label])
        ax.set_title(title, loc="left", fontweight="bold", fontsize=8)
        ax.set_xlim(-0.8, 23)
        ax.set_xticks([0, 10, 20])
        ax.set_ylim(5.6, -0.6)
        ax.set_xlabel("Key-event recall (%)")
    axs[0].set_yticks(range(6), MODELS + ["Pooled"])
    handles = [Line2D([], [], marker="o", color=COLORS[c], linestyle="None", label=c)
               for c in ["Event", "SE Event"]]
    fig.legend(handles=handles, loc="upper center", ncol=2, frameon=False,
               bbox_to_anchor=(0.57, 1))
    fig.text(0.57, 0.85, "Filled: within information boundary   |   Open: beyond information boundary",
             ha="center", fontsize=7.5)
    save(fig, "recovery_gain", r"Key-event recall by event date and model (152-question subset; 7-day gate). Values pool matched key-event slots within each bin. Filled markers denote events within the condition's information boundary; open markers denote events beyond it. Event has no retrieval, so both post-cutoff bins require inference; SE Event can retrieve pre-forecast evidence, so only the final bin requires foresight. Being within the boundary does not guarantee that an event was observed. Pooled values aggregate slots across models; paired recall differences and bootstrap intervals are reported in Table~\ref{tab:horizon_recall}.", {c: data[c] for c in ["Causal", "SE Graph"]})


def date_gate() -> None:
    gates = ["gate3", "gate7", "gate14", "fixed"]
    raw = {g: read(f"metrics_{g}.json")["avg"] for g in gates}
    ker = {name: [100 * raw[g][c]["key_event_recall"] for g in gates] for c, name in CONDITIONS.items()}
    mae = [mean(raw[g][c]["temporal_mae_days"] for c in list(CONDITIONS)[:3]) for g in gates]
    fig, axs = plt.subplots(1, 3, figsize=(7.1, 2.8), gridspec_kw={"width_ratios": [2.3, 1.1, 2]})
    fig.subplots_adjust(left=0.075, right=0.98, bottom=0.21, top=0.73, wspace=0.48)
    for ax in axs:
        style(ax, "y")
    markers = ["o", "s", "^", "D"]
    for j, ((name, vals), marker) in enumerate(zip(ker.items(), markers)):
        axs[0].plot([3, 7, 14], vals[:3], marker=marker, color=COLORS[name],
                    linestyle="--" if name == "Real-Time" else "-", label=name, markersize=4)
        axs[1].plot(j, vals[3], marker=marker, color=COLORS[name], markersize=5)
    for ax in axs[:2]:
        ax.set_ylim(0, 19)
        ax.set_yticks([0, 5, 10, 15])
    axs[0].axvspan(6.6, 7.4, color="#EDF1F5", zorder=0)
    axs[0].set_xticks([3, 7, 14], ["3", "7*", "14"])
    axs[0].set_xlabel("Date gate (days; * reported)")
    axs[0].set_ylabel("Key-event recall (%)")
    axs[0].set_title("(a) Date-gated recall", loc="left", fontweight="bold")
    axs[1].set_xlim(-0.6, 3.6)
    axs[1].set_xticks([1.5], ["No gate"])
    axs[1].set_title("(b) No gate", loc="left", fontweight="bold")
    axs[2].plot(range(3), mae[:3], "o-", color="#485B73", markersize=4)
    axs[2].plot(3, mae[3], "D", color="#485B73", markersize=5)
    axs[2].set_yscale("log")
    axs[2].set_ylim(0.5, 700)
    axs[2].set_yticks([1, 10, 100], ["1", "10", "100"])
    axs[2].set_xticks(range(4), ["3", "7", "14", "None"])
    axs[2].set_xlabel("Date gate (days)")
    axs[2].set_ylabel("MAE (days, log scale)")
    axs[2].set_title("(c) Temporal error", loc="left", fontweight="bold")
    for x, v in enumerate(mae):
        axs[2].annotate(f"{v:.1f}", (x, v), xytext=(0, 7), textcoords="offset points", ha="center", fontsize=8)
    handles, labels = axs[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 1.01))
    save(fig, "date_gate_sensitivity", r"Date-gate sensitivity on the 152-question subset. (a) KER under 3-, 7-, and 14-day gates; the shaded 7-day gate is used in the main results. (b) Removing the gate, shown separately on the same KER scale. (c) Mean temporal error of accepted matches, with a logarithmic axis. Temporal MAE averages Event, SE Event, and Near-Resolution equally; Real-Time is shown only in the KER panels. Values are taken from the saved evaluations without additional model calls.", {"ker": ker, "mae": mae, "gates": gates})


def event_timing() -> None:
    data = read("knowable_events.json")["events"]
    bins = ["background", "recent", "future"]
    labels = ["Before/on training cutoff", "Cutoff to forecast date", "On/after forecast date"]
    colors = ["#BAC4D0", "#3E6FA8", "#EDBD7D"]
    fig, axs = plt.subplots(1, 2, figsize=(7.1, 3.05), sharey=True)
    fig.subplots_adjust(left=0.18, right=0.94, bottom=0.2, top=0.75, wspace=0.30)
    for ax, cond, title in zip(axs, ["Causal", "SE Graph"], ["(a) Event", "(b) SE Event"]):
        style(ax)
        for y, model in enumerate(MODELS):
            r = data[cond][model]
            assert abs(sum(r[b] for b in bins) - 100) < 1e-7
            left = 0
            for b, color in zip(bins, colors):
                v = r[b]
                ax.barh(y, v, left=left, color=color, edgecolor="white", height=0.65, linewidth=0.6)
                ax.text(left + v/2, y, f"{v:.0f}", ha="center", va="center",
                        color="white" if b == "recent" else "#29323B", fontsize=8)
                left += v
            ax.text(103, y, str(r["n"]), ha="left", va="center", fontsize=8, color="#5E6670")
        ax.text(103, -0.72, "n", fontsize=8, color="#5E6670")
        ax.set_xlim(0, 100)
        ax.set_ylim(4.6, -0.65)
        ax.set_xticks([0, 25, 50, 75, 100])
        ax.set_xlabel("Share of dated forecast events (%)")
        ax.set_title(title, loc="left", fontweight="bold", pad=16)
    axs[0].set_yticks(range(5), MODELS)
    fig.legend([Patch(color=c) for c in colors], labels, loc="upper center", ncol=3,
               frameon=False, fontsize=8, bbox_to_anchor=(0.51, 1.01), columnspacing=1.2)
    save(fig, "forecast_event_timing", r"When agents place their forecast events, by model and condition. Bars show the share of dated forecast events in each temporal bin; labels are rounded percentages and $n$ is the number of dated events. Bins use each model's training cutoff and each run's recorded simulated date. Retrieval shifts the event distribution toward developments between the cutoff and forecast date. Percentages may sum to 99 or 101 after rounding.", {c: data[c] for c in ["Causal", "SE Graph"]})


def rank_stability() -> None:
    data = read("keyset_robustness.json")
    rows = data["systems"]
    assert len(rows) == 20
    fig, axs = plt.subplots(1, 2, figsize=(7.1, 5.65), sharey=True, gridspec_kw={"width_ratios": [1.2, 1]})
    fig.subplots_adjust(left=0.33, right=0.98, bottom=0.11, top=0.88, wspace=0.2)
    labels = []
    for y, r in enumerate(rows):
        model, cond = r["system"].split(" | ")
        cond = {"Causal": "Event", "SE Graph": "SE Event", "Near-Res": "Near-Res."}.get(cond, cond)
        color = COLORS[cond]
        labels.append(f"{model} / {cond}")
        axs[0].hlines(y, r["rank_lo"], r["rank_hi"], color=color, linewidth=2, alpha=0.7)
        axs[0].plot(r["rank"], y, "o", color=color, markersize=3.8)
        axs[1].plot([r["ker"], r["ker_no_repaired"]], [y, y], color=color, linewidth=1)
        axs[1].plot(r["ker"], y, "o", color=color, markersize=3.8)
        axs[1].plot(r["ker_no_repaired"], y, "o", markerfacecolor="white", markeredgecolor=color, markersize=3.8)
    for ax in axs:
        style(ax)
        ax.set_ylim(19.6, -0.6)
        ax.axhline(6.5, color="#CED4DA", linewidth=0.8)
        ax.axhline(9.5, color="#CED4DA", linewidth=0.8)
    axs[0].set_yticks(range(20), labels, fontsize=7.5)
    axs[0].set_xlim(0.5, 20.5)
    axs[0].set_xticks([1, 5, 10, 15, 20])
    axs[0].set_xlabel("Rank (1 = highest KER)")
    axs[0].set_title("(a) Key-set perturbation", loc="left", fontweight="bold", pad=10)
    axs[1].set_xlim(0, 18)
    axs[1].set_xticks([0, 5, 10, 15])
    axs[1].set_xlabel("Key-event recall (%)")
    axs[1].set_title("(b) Reference subset", loc="left", fontweight="bold", pad=10)
    fig.legend([Line2D([], [], marker="o", color="#536373", linestyle="None"),
                Line2D([], [], marker="o", color="#536373", markerfacecolor="white", linestyle="None")],
               ["Full key set", "Repaired events removed"], ncol=2, loc="upper right", frameon=False)
    save(fig, "keyset_rank_stability", r"Key-event set robustness for 20 model--condition systems. (a) Points show the full-set KER rank; bars span the 2.5th--97.5th percentiles of ranks over 500 draws, each removing 30\% of key events, summarizing sensitivity to the reference subset. (b) Full-set KER (filled) and KER after removing the 258 repaired key events (open). Rows are ordered by full-set rank; horizontal rules separate the three groups described in the text; the first-ranked system lies anywhere from 1st to 6th. Colors identify conditions consistently across panels.", data)


def main() -> None:
    global OUT, DEST
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=OUT)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--copy-to", type=Path, help="Copy the four PDFs into a LaTeX assets directory")
    args = parser.parse_args()
    OUT = args.input_dir
    DEST = args.output_dir or OUT / "figure_candidates"
    DEST.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8.5, "axes.titlesize": 9,
                         "axes.labelsize": 8.5, "pdf.fonttype": 42, "ps.fonttype": 42,
                         "axes.spines.top": False, "axes.spines.right": False})
    recovery()
    date_gate()
    event_timing()
    rank_stability()
    (DEST / "plotted_data.json").write_text(json.dumps(DATA, indent=2), encoding="utf-8")
    blocks = ["% Figure candidates; not included by the manuscript.\n% Copy PDFs beside this file or update the graphics paths.\n"]
    for name, caption in CAPTIONS.items():
        blocks.append("\\begin{figure*}[t]\n\\centering\n"
                      f"\\includegraphics[width=\\textwidth]{{{name}.pdf}}\n"
                      f"\\caption{{{caption}}}\n\\label{{fig:{name}}}\n\\end{{figure*}}\n")
    (DEST / "figure_candidates.tex").write_text("\n".join(blocks), encoding="utf-8")
    if args.copy_to:
        args.copy_to.mkdir(parents=True, exist_ok=True)
        for name in CAPTIONS:
            shutil.copy2(DEST / f"{name}.pdf", args.copy_to / f"{name}.pdf")
    print(f"Saved {len(CAPTIONS)} figures (PDF + PNG), plotted data, and LaTeX blocks to {DEST}")


if __name__ == "__main__":
    main()
