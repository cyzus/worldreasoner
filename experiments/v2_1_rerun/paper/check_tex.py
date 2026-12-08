"""Check every data table and the key in-text numbers of the paper against outputs/.

    python check_tex.py            # PASS/FAIL per table, exit 1 on any failure

Tables are compared numerically: from each tabular row after the header, the
numeric cells are read in order and each must equal the regenerated value
rounded to the decimals printed. In-text numbers are checked as exact
substrings built from the regenerated values.
"""

import json
from pathlib import Path
import re
import sys
from statistics import mean

from common import COND_NAME, MODELS, OUT, ROOT, TEX, paper_name

SEC = TEX / "sections"
APP = SEC / "appendix"
MC = ROOT / "experiments/model_consistency"
FAILS = []


def J(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- tex parsing

def check_figure(name, plotted, expected):
    import hashlib
    bad = []
    if plotted != expected:
        bad.append("plotted values differ from saved aggregates")
    source = OUT / "figure_candidates" / f"{name}.pdf"
    installed = TEX / "assets" / f"{name}.pdf"
    if not installed.exists() or hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(installed.read_bytes()).digest():
        bad.append("manuscript PDF asset differs from generated figure")
    text = (APP / "G_model_results.tex").read_text(encoding="utf-8")
    if f"assets/{name}.pdf" not in text or f"fig:{name}" not in text:
        bad.append("figure missing from manuscript")
    report(f"fig:{name} (App. G)", bad)


def table_rows(path, label):
    """Data rows (lists of cell strings) of the table carrying \\label{label}."""
    text = path.read_text(encoding="utf-8")
    end = text.index(f"\\label{{{label}}}")
    start = text.rindex("\\begin{tabular}", 0, end)
    body = text[start:text.index("\\end{tabular}", start)]
    rows = []
    # Data rows follow the first \midrule; header rows carry no numbers.
    for line in body[body.index("\\midrule"):].splitlines():
        line = line.strip()
        if "&" in line:
            row = [c.strip() for c in line.rstrip("\\").split("&")]
            if numbers(row):
                rows.append(row)
    return rows


def clean(cell):
    cell = re.sub(r"\\multicolumn\{\d+\}\{\w+\}\{(.*)\}$", r"\1", cell)
    cell = re.sub(r"\\cellcolor\{[^}]*\}", "", cell)
    cell = re.sub(r"\\textbf\{([^}]*)\}", r"\1", cell)
    cell = re.sub(r"\\boldsymbol\{([^}]*)\}", r"\1", cell)
    for a, b in (("$-$", "-"), ("$+$", "+"), ("\\%", ""), ("\\,", ""), ("pp", ""), ("$", "")):
        cell = cell.replace(a, b)
    return cell.strip()


NUM = re.compile(r"[-+]?\d*\.?\d+")


def numbers(row):
    out = []
    for cell in map(clean, row):
        if re.fullmatch(r"\d{4}-\d{2}", cell) or not re.fullmatch(r"[-+\d.\s\[\],()/]+", cell):
            continue
        out += NUM.findall(cell)
    return out


def matches(tok, val):
    if val is None:
        return False
    d = len(tok.split(".")[1]) if "." in tok else 0
    return abs(float(tok) - val) <= 0.5 * 10 ** -d + 1e-9


def check_table(name, path, label, expected):
    """expected: one list of values per data row, in printed order."""
    rows = table_rows(path, label)
    bad = []
    if len(rows) != len(expected):
        bad.append(f"{len(rows)} tex rows vs {len(expected)} expected")
    for i, (row, exp) in enumerate(zip(rows, expected)):
        toks = numbers(row)
        if len(toks) != len(exp):
            bad.append(f"row {i + 1} ({clean(row[0])}): {len(toks)} numbers vs {len(exp)} expected")
            continue
        for t, v in zip(toks, exp):
            if not (any(matches(t, x) for x in v) if isinstance(v, tuple) else matches(t, v)):
                bad.append(f"row {i + 1} ({clean(row[0])}): printed {t}, regenerated {v}")
    report(name, bad)


def check_text(name, path, snippets):
    text = path.read_text(encoding="utf-8")
    report(name, [f"missing: {s!r}" for s in map(paper_name, snippets) if s not in text])


def report(name, bad):
    print(f"{'PASS' if not bad else 'FAIL'}  {name}")
    for b in bad:
        print("      ", b)
    if bad:
        FAILS.append(name)


# ---------------------------------------------------------------- helpers

def pct(x):
    return None if x is None else 100 * x


def cell(m, c, model):
    return m["cell"][f"{c}::{model}"]


def avgc(m, c):
    return m["avg"][c]


def f1(x):
    return f"{x:.1f}"


# ---------------------------------------------------------------- tables

def main_tables():
    g7 = J("metrics_gate7.json")
    rows = []
    for mo in MODELS:
        c = lambda k: cell(g7, k, mo)  # noqa: E731
        rows.append([pct(c("vanilla_llm")["is_correct"]),
                     pct(c("structured_scenario")["is_correct"]), pct(c("structured_scenario")["key_event_recall"]),
                     pct(c("search_enabled")["is_correct"]), pct(c("search_enabled")["exact_source_precision"]),
                     *(pct(c(k)[f]) for k in ("worldreasoner", "oracle")
                       for f in ("is_correct", "key_event_recall", "exact_source_precision")),
                     pct(c("real_time")["is_correct"]), pct(c("real_time")["key_event_recall"])])
    a = lambda k: avgc(g7, k)  # noqa: E731
    rows.append([pct(a("vanilla_llm")["is_correct"]),
                 pct(a("structured_scenario")["is_correct"]), pct(a("structured_scenario")["key_event_recall"]),
                 pct(a("search_enabled")["is_correct"]), pct(a("search_enabled")["exact_source_precision"]),
                 *(pct(a(k)[f]) for k in ("worldreasoner", "oracle")
                   for f in ("is_correct", "key_event_recall", "exact_source_precision")),
                 pct(a("real_time")["is_correct"]), pct(a("real_time")["key_event_recall"])])
    check_table("tab:permodel_results (Sec. 5)", SEC / "05_experiments.tex", "tab:permodel_results", rows)

    ct = J("conditional_tests.json")
    rows = []
    for v in ct.values():  # file order matches the table: three KER rows, then three SrcP rows
        c, i = pct(v["correct"]), pct(v["incorrect"])
        # Printed pooled gap may be the difference of the rounded parts.
        rows.append([v["n"], c, i, (100 * v["diff"], round(c, 1) - round(i, 1)), 100 * v["within_diff"],
                     v["p_within"], v["p_within_holm"]])
    check_table("tab:conditional_quality (App. G)", APP / "G_model_results.tex", "tab:conditional_quality", rows)

    def abl(conds):
        return [[152, *(v for k in conds for v in (pct(cell(g7, k, mo)["is_correct"]), cell(g7, k, mo)["brier_score"],
                                                     cell(g7, k, mo)["log_score"]))] for mo in MODELS]
    check_table("tab:model_results_a (App. G)", APP / "G_model_results.tex", "tab:model_results_a",
                abl(("vanilla_llm", "structured_scenario", "search_enabled"))
                + abl(("worldreasoner", "oracle", "real_time")))

    rows = [[pct(cell(g7, "structured_scenario", mo)["key_event_recall"]),
             pct(cell(g7, "search_enabled", mo)["exact_source_precision"]),
             *(pct(cell(g7, k, mo)[f]) for k in ("worldreasoner", "oracle")
               for f in ("key_event_recall", "exact_source_precision")),
             pct(cell(g7, "real_time", mo)["key_event_recall"])] for mo in MODELS]
    check_table("tab:model_results_ker (App. G)", APP / "G_model_results.tex", "tab:model_results_ker", rows)

    rows = []
    for mo in MODELS:
        s = g7["cond_model"][f"worldreasoner::{mo}"]
        C, I = s["C"], s["I"]
        dk, ds = 100 * (C["ker"] - I["ker"]), 100 * (C["srcp"] - I["srcp"])
        # Printed gaps may be the difference of the rounded parts.
        rows.append([C["n"], pct(C["ker"]), pct(C["srcp"]), I["n"], pct(I["ker"]), pct(I["srcp"]),
                     (dk, round(pct(C["ker"]), 1) - round(pct(I["ker"]), 1)),
                     (ds, round(pct(C["srcp"]), 1) - round(pct(I["srcp"]), 1))])
    check_table("tab:conditional_quality_model (App. G)", APP / "G_model_results.tex",
                "tab:conditional_quality_model", rows)

    rows = [[pct(cell(g7, k, mo)[f]) for f in ("market_signal_recall", "market_signal_precision",
                                              "turning_point_signal_recall", "turning_point_signal_precision")]
            for k in ("structured_scenario", "worldreasoner") for mo in MODELS]
    check_table("tab:forecast_market_signal_recall (App. G)", APP / "G_model_results.tex",
                "tab:forecast_market_signal_recall", rows)

    s7 = J("metrics_sem7.json")
    rows = []
    for k in ("structured_scenario", "worldreasoner", "oracle", "real_time"):
        for f in ("event_f1", "key_event_recall", "key_event_precision"):
            h, s = pct(avgc(g7, k)[f]), pct(avgc(s7, k)[f])
            rows.append([h, s, round(s, 1) - round(h, 1)])
    check_table("tab:semantic_robustness (App. G)", APP / "G_model_results.tex", "tab:semantic_robustness", rows)

    rows, mae = [], {}
    for run in ("gate3", "gate7", "gate14", "fixed"):
        m = J(f"metrics_{run}.json")
        ker = [pct(avgc(m, k)["key_event_recall"]) for k in ("structured_scenario", "worldreasoner", "oracle")]
        maes = [avgc(m, k)["temporal_mae_days"] for k in ("structured_scenario", "worldreasoner", "oracle")]
        mae[run] = maes
        rows.append([*ker[:3], pct(avgc(m, "real_time")["key_event_recall"]), mean(ker), mean(maes)])
    plotted = J("figure_candidates/plotted_data.json")["date_gate_sensitivity"]
    expected = {"gates": ["gate3", "gate7", "gate14", "fixed"],
                "mae": [mean(mae[g]) for g in ("gate3", "gate7", "gate14", "fixed")],
                "ker": {name: [rows[i][j] for i in range(4)] for j, name in enumerate(["Event", "SE Event", "Near-Res.", "Real-Time"])}}
    check_figure("date_gate_sensitivity", plotted, expected)

    lo, hi = min(mae["fixed"]), max(mae["fixed"])
    fx = J("metrics_fixed.json")
    check_text("date-gate text (App. G)", APP / "G_model_results.tex", [
        f"Temporal MAE rises to {mean(mae['fixed']):.1f} days ({lo:.0f}--{hi:.0f} days by condition)",
        f"matches are on average {avgc(fx, 'structured_scenario')['temporal_mae_days']:.0f} days away",
        f"raises Overall KER from {rows[0][4]:.1f}\\% to {rows[2][4]:.1f}\\% and Temporal MAE from "
        f"{mean(mae['gate3']):.1f} to {mean(mae['gate14']):.1f} days",
    ])

    a = lambda k, f="is_correct": f1(pct(avgc(g7, k)[f]))  # noqa: E731
    check_text("Sec. 5 aggregate text", SEC / "05_experiments.tex", [
        f"(Event {a('structured_scenario')}\\% vs.\\ Vanilla {a('vanilla_llm')}\\%)",
        f"(Search-Enabled {a('search_enabled')}\\%)", f"(SE Event {a('worldreasoner')}\\%)",
        f"Near-Resolution reaches {a('oracle')}\\%", f"Real-Time reaches {a('real_time')}\\%",
        f"KER ({a('real_time', 'key_event_recall')}\\%)",
        f"from {a('structured_scenario', 'key_event_recall')}\\% for Event to "
        f"{a('worldreasoner', 'key_event_recall')}\\% for SE Event",
        f"flat at {f1(pct(cell(g7, 'worldreasoner', 'DS V4 Pro')['key_event_recall']))}\\% vs.\\ "
        f"{f1(pct(cell(g7, 'oracle', 'DS V4 Pro')['key_event_recall']))}\\%",
        f"the {g7['n_common']}-question evaluation subset",
    ])


def robustness_tables():
    k = J("keyset_robustness.json")
    check_figure("keyset_rank_stability", J("figure_candidates/plotted_data.json")["keyset_rank_stability"],
                 {key: v for key, v in k.items() if key != "human_rejected"})  # not plotted

    first = [s for s in k["systems"] if s["rank_lo"] == 1]
    h = k["human_rejected"]
    check_text("keyset text (App. G)", APP / "G_model_results.tex", [
        f"median Kendall $\\tau = {k['tau_drop_key']['median']:.2f}$, 2.5\\% quantile {k['tau_drop_key']['q025']:.2f}",
        f"(median $\\tau = {k['tau_drop_reference']['median']:.2f}$, 2.5\\% quantile {k['tau_drop_reference']['q025']:.2f})",
        f"all {k['repaired_keys']} of the subset's {k['total_keys']} key events ({100 * k['repaired_keys'] / k['total_keys']:.0f}\\%)",
        f"($\\tau = {k['tau_no_repaired']:.2f}$)",
        f"the first-ranked system lies anywhere from 1st to {k['systems'][0]['rank_hi']}th",
        f"any of the first {['', 'one', 'two', 'three', 'four', 'five', 'six'][len(first)]} of which can rank first",
        f"removing the {h['clear_reject']['dropped_keys']} clear rejections",
        f"gives $\\tau = {h['clear_reject']['tau']:.2f}$",
        f"removing the {h['gate_fail']['dropped_keys']} gate failures gives $\\tau = {h['gate_fail']['tau']:.2f}$",
        f"out of {h['rated_keys']} rated key events",
    ])
    assert max(h[c]["max_abs_change"] for c in ("clear_reject", "gate_fail")) < 0.5, "human-rejected drop: 'within 0.5 points' no longer holds"

    c = J("compound_score.json")
    check_table("tab:compound_score (App. G)", APP / "G_model_results.tex", "tab:compound_score",
                [[s["E"], s["R"], s["O"], s["n"], s["add"], s["add_rank"], s["geo"], s["geo_rank"]]
                 for s in c["systems"]])
    check_text("compound text (App. G)", APP / "G_model_results.tex", [
        f"({c['n_range'][0]}--{c['n_range'][1]} per system)",
        f"(Kendall $\\tau = {c['tau_add_geo']:.2f}$)", f"($\\tau = {c['tau_add_O']:.2f}$ with $O$)",
        f"($\\tau = {c['tau_geo_O']:.2f}$ with $O$)",
    ])

    recovery_foresight()


def recovery_foresight():
    ke = J("knowable_events.json")
    rec, dl, ev, acc = ke["recall"], ke["delta"], ke["events"], ke["accuracy"]
    order = ["Gemini 3 Flash", "Gemini 3.1 Pro", "DS V4 Flash", "DS V4 Pro", "GPT-4o"]
    bins = ["background", "recent", "future"]
    conds = ["Causal", "SE Graph", "Near-Res"]
    G = APP / "G_model_results.tex"

    def r(c, m, b):
        return rec[c][m][b]["recall"]

    def ci(d):
        return [d["diff"], *d["ci"]]

    def s(x, d=1):
        t = f"{x:.{d}f}"
        return "$-$" + t[1:] if t.startswith("-") else t

    def rng(vals, d=1):
        return f"{s(min(vals), d)}--{s(max(vals), d)}"

    # fig:recovery_foresight is drawn by figures.py; its plotted values must match.
    fig = J("figures.json")["recovery"]
    off = [f"{c}/{b}" for c in ("Causal", "SE Graph") for b in bins if abs(fig[c][b] - r(c, "pooled", b)) > 1e-9]
    report("fig:recovery_foresight (Sec. 5)", [f"{k} differs from knowable_events.json; rerun figures.py" for k in off])
    a = lambda k: acc[k]  # noqa: E731
    hp, fp = dl["hind"]["pooled"], dl["fore"]["pooled"]
    check_text("recovery text (Sec. 5)", SEC / "05_experiments.tex", [
        f"from {s(r('Causal', 'pooled', 'recent'))}\\% without retrieval to {s(r('SE Graph', 'pooled', 'recent'))}\\% with SE Graph",
        f"before the cutoff ({s(r('Causal', 'pooled', 'background'))}\\% vs.\\ {s(r('SE Graph', 'pooled', 'background'))}\\%)",
        f"after the forecast date ({s(r('Causal', 'pooled', 'future'))}\\% vs.\\ {s(r('SE Graph', 'pooled', 'future'))}\\%)",
        f"SE Graph gains {s(hp['diff'])} points over Causal Simulation, against {s(fp['diff'])} for future events "
        f"(95\\% CIs {s(hp['ci'][0])} to {s(hp['ci'][1])} and {s(fp['ci'][0])} to {s(fp['ci'][1])};",
        f"correct more often ({s(a('SE Graph::hind::any')['a'])}\\% vs.\\ {s(a('SE Graph::hind::any')['b'])}\\%), but the "
        "difference is not significant once forecasts are compared within the same question",
    ])

    rows = [ci(dl["hind"][m]) + ci(dl["fore"][m])
            for m in order + ["pooled"]]
    check_table("tab:horizon_recall (App. G)", G, "tab:horizon_recall", rows)
    for name, source in [("recovery_gain", rec), ("forecast_event_timing", ev)]:
        check_figure(name, J("figure_candidates/plotted_data.json")[name], {c: source[c] for c in ("Causal", "SE Graph")})
    check_table("tab:recovery_accuracy (App. G)", G, "tab:recovery_accuracy",
                [[a(f"{c}::{sd}::any")[k] for k in ("a", "n_a", "b", "n_b", "p", "p_within")]
                 + [a(f"{c}::{sd}::gap")[k] for k in ("a", "b", "p", "p_within")]
                 for c in ("Causal", "SE Graph") for sd in ("hind", "fore")])
    nk = {b: rec["Causal"]["pooled"][b]["n"] for b in bins}
    tot = sum(nk.values())
    check_text("recovery text (App. G)", G, [
        f"{nk['background']:,} key-event slots fall before the cutoff, {nk['recent']:,} between cutoff and forecast "
        f"date, and {nk['future']:,} after it ({100 * (nk['background'] + nk['recent']) / tot:.1f}\\% before the "
        f"forecast date); none is undated",
        f"({s(r('SE Graph', 'Gemini 3 Flash', 'future'))}\\% vs.\\ {s(r('Causal', 'Gemini 3 Flash', 'future'))}\\%)",
        f"stays low for every model ({rng([r('Causal', m, 'recent') for m in order])}\\%)",
        f"place {rng([ev['Causal'][m]['background'] for m in order[:4]], 0)}\\% of dated events before their cutoff",
        f"that share falls to {rng([ev['SE Graph'][m]['background'] for m in order], 0)}\\%",
        f"the largest share ({rng([ev['SE Graph'][m]['recent'] for m in order], 0)}\\%)",
        f"Only the SE Graph recovery difference is significant across forecast rows ($p = {a('SE Graph::hind::any')['p']:.3f}$); "
        f"within questions it shrinks to {s(100 * a('SE Graph::hind::any')['within_diff'])} points "
        f"($p_{{\\text{{q}}}} = {a('SE Graph::hind::any')['p_within']:.3f}$, "
        f"{a('SE Graph::hind::any')['mixed_questions']} questions with both groups)",
    ])
    # Qualitative claims in the App. G and Sec. 5 text.
    bad = []
    if any(dl["hind"][m]["ci"][0] <= 0 for m in order):
        bad.append("a per-model recovery interval includes zero")
    up = {m for m in order if dl["fore"][m]["ci"][0] > 0}
    down = {m for m in order if dl["fore"][m]["ci"][1] < 0}
    if up != {"DS V4 Flash", "Gemini 3.1 Pro"} or down != {"Gemini 3 Flash"}:
        bad.append(f"foresight intervals excluding zero: up {sorted(up)}, down {sorted(down)}")
    if not fp["ci"][0] < 0 < fp["ci"][1]:
        bad.append("pooled foresight interval excludes zero")
    tests = {k: v for k, v in acc.items() if not k.startswith("Near-Res")}
    survivors = sorted(k for k, v in tests.items() if v["p"] < 0.05 / len(tests))
    if survivors != ["SE Graph::hind::any"] or len(tests) != 8:
        bad.append(f"Bonferroni survivors {survivors} over {len(tests)} tests")
    if any(v["p_within"] < 0.05 for v in tests.values()):
        bad.append("a within-question recovery test reaches p < 0.05")
    report("recovery claims (Sec. 5, App. G)", bad)


def contamination_tables():
    c = J("contamination.json")
    order = ["Gemini 3 Flash", "Gemini 3.1 Pro", "DS V4 Flash", "DS V4 Pro", "GPT-4o"]
    check_table("tab:contamination_vanilla (App. E)", APP / "E_contamination.tex", "tab:contamination_vanilla",
                [[c[m]["all_n"], c[m]["all_acc"], c[m]["filt_n"], c[m]["filt_acc"], c[m]["excluded"], c[m]["delta"],
                  c[m]["shared_acc"]] for m in order])
    p = J("cutoff_probe.json")
    import hashlib
    bad = []
    if J("figure_candidates/cutoff_probe_heatmap_data.json") != p:
        bad.append("plotted cutoff-probe data differs from aggregate")
    generated = OUT / "figure_candidates/cutoff_probe_heatmap.pdf"
    installed = TEX / "assets/cutoff_probe_heatmap.pdf"
    if not installed.exists() or hashlib.sha256(generated.read_bytes()).digest() != hashlib.sha256(installed.read_bytes()).digest():
        bad.append("installed cutoff-probe asset differs")
    source = (APP / "E_contamination.tex").read_text(encoding="utf-8")
    if "fig:cutoff_probe" not in source or "assets/cutoff_probe_heatmap.pdf" not in source:
        bad.append("cutoff-probe figure missing from manuscript")
    report("fig:cutoff_probe (App. E)", bad)
    check_text("cutoff probe text (App. E)", APP / "E_contamination.tex", [f"with {p['n_events']} verified key events"])

    f = J("figures.json")["sliding"]
    rng = lambda k: f"{min(v[k]['acc'] for v in f.values()):.1f}--{max(v[k]['acc'] for v in f.values()):.1f}"  # noqa: E731
    check_text("sliding-window text (Sec. 5)", SEC / "05_experiments.tex", [
        f"Early ({rng('early')}\\%)", f"Near-Resolution ({rng('near_res')}\\%)", f"Real-Time ({rng('real_time')}\\%)",
    ])

    # Reference-collection size in the SrcP definition (Sec. 3): C_i^H after post-resolution removal.
    from statistics import median
    from common import load_rows
    ref = {r["question_id"]: r["hindsight_source_articles"] for r in load_rows()}
    check_text("SrcP reference collection size (Sec. 3)", SEC / "03_benchmark.tex", [
        f"of question-relevant articles (median {median(ref.values()):.0f}),",
    ])
    # Question examples (App. question examples): prose claims follow the generated table.
    ex = J("question_examples.json")
    q1, q2, q3 = (d["se_event"] for d in ex)
    kers = sorted(s["ker"] for s in q2 if s["ker"] is not None)
    problems = []
    if sum(s["correct"] for s in q1) != 3 or max(s["ker"] for s in q1) > 0.2:
        problems.append("Q1: expected three correct models, KER at most .20")
    if not all(e["date"] > ex[0]["forecast_date"] for e in ex[0]["key_events"]):
        problems.append("Q1: expected every key event after the forecast date")
    right = [s for s in q3 if s["correct"]]
    wrong = [s for s in q3 if not s["correct"]]
    if len(right) != 1 or right[0]["ker"] is not None or not all(s["srcp"] and s["ker"] for s in wrong):
        problems.append("Q3: expected one correct model with no events; wrong models cite and recover")
    report("question examples (App.)", problems)
    check_text("question examples (App.)", SEC / "appendix/N_question_examples.tex", [
        "In Q1, every key event comes after the forecast date; three models answer correctly, but none recovers more than one key event.",
    ])
    # Brier means (Sec. 5.2) and the calibration panel (Sec. 5.3), on the binary and multiple-choice questions of the subset.
    c = J("figures.json")["calibration"]
    br = {k: f"{v:.3f}"[1:] for k, v in c["brier"].items()}
    top = {k: c["bins"][k][-1] for k in ("vanilla_llm", "worldreasoner")}
    if round(top["vanilla_llm"]["conf"]) != round(top["worldreasoner"]["conf"]):
        report("calibration (Sec. 5)", ["top-bin confidence differs between Vanilla and SE Event"])
    lo, hi = sorted([br["search_enabled"], br["worldreasoner"]])
    check_text("Brier and calibration text (Sec. 5)", SEC / "05_experiments.tex", [
        f"over the {c['n_questions']} binary and multiple-choice questions, where it is defined; per model in "
        f"Appendix~\\ref{{app:outcome_quality}}): {br['vanilla_llm']} for Vanilla and "
        f"{br['structured_scenario']} for Event",
        f"vs.\\ {lo}--{hi} with retrieval",
        f"about {top['worldreasoner']['conf']:.0f}\\% confidence are correct {top['worldreasoner']['acc']:.0f}\\% "
        f"of the time with SE Event but only {top['vanilla_llm']['acc']:.0f}\\% with Vanilla",
    ])
    check_text("calibration caption (Sec. 5)", SEC / "05_experiments.tex", [
        f"{c['n_questions']} binary and multiple-choice questions; bins with fewer than 20 forecasts omitted",
    ])


def annotation_tables():
    a = J("annotation.json")
    t1, t2, t3 = a["t1"], a["t2"], a["t3"]
    cuts = ["gate", "support_full", "support_full_or_partial", "date_correct_or_near",
            "date_not_incorrect", "entity_correct"]
    check_table("tab:annotation_t1 (App. C)", APP / "C_annotation.tex", "tab:annotation_t1",
                [[t1[c]["rate"], *t1[c]["ci"], t1[c]["ac1"], t1[c]["kappa"]] for c in cuts])
    signals = ["repaired_event", "model_date_near_match", "model_support_partial", "article_far_from_event_date",
               "article_predates_event", "model_date_unclear", "model_entity_ambiguous", "model_support_none"]
    g = t2["groups"]
    check_table("tab:annotation_t2 (App. C)", APP / "C_annotation.tex", "tab:annotation_t2",
                [[t2["gate"]["items"], t2["gate"]["rate"], t2["support_full"]["rate"]],
                 *([g[p]["items"], g[p]["gate"], g[p]["support_full"]] for p in ("pool=frame", "pool=excluded")),
                 *([g[f"signal={s}"]["items"], g[f"signal={s}"]["gate"], g[f"signal={s}"]["support_full"]]
                   for s in signals)])
    ks = t3["key_share"]
    check_table("tab:annotation_t3 (App. C)", APP / "C_annotation.tex", "tab:annotation_t3", [
        [ks["all"]["items"], ks["all"]["key_share"]],
        [ks["source=polymarket"]["items"], ks["source=news"]["items"],
         ks["source=polymarket"]["key_share"], ks["source=news"]["key_share"]],
        [t3["near"]["items"], t3["far"]["items"], t3["near"]["key_share"], t3["far"]["key_share"]],
        [ks["selected=True"]["items"], ks["selected=True"]["key_share"]],
        [ks["selected=False"]["items"], ks["selected=False"]["key_share"]],
        [t3["within_question"]["diff"], *t3["within_question"]["ci"]],
        [t3["by_rank"][r]["key_share"] for r in "12345"],
    ])
    st = t1["groups"]
    ranks = [t3["by_rank"][r]["items"] for r in "12345"]
    ac1 = t3["ac1_direction_by_outcome"]
    wn = t3["without_No"]
    text = lambda x: f"{x:.2f}"[1:]  # noqa: E731  .56 style
    check_text("annotation text (App. C)", APP / "C_annotation.tex", [
        f"For T1/T2, {t1['raters'] + a['pilot_raters_dropped']} participants submitted. "
        f"The {a['pilot_raters_dropped']} pilot participants",
        f"leaving {t1['raters']}",
        f"For T3, {t3['participants']} participants submitted and {t3['excluded']} were excluded",
        f"eligible ({st['status=eligible']['items']}) {st['status=eligible']['gate']:.0f}; "
        f"repaired ({st['status=eligible_repaired']['items']}) {st['status=eligible_repaired']['gate']:.0f}",
        f"{t1['gate']['ratings']} ratings from {t1['raters']} raters",
        f"{t2['gate']['items']} targeted pairs, {t2['gate']['ratings']} ratings",
        f"AC1: gate {text(t2['gate']['ac1'])}, source full {text(t2['support_full']['ac1'])}, "
        f"date {text(t2['date_correct_or_near']['ac1'])}, entity {text(t2['entity_correct']['ac1'])}",
        f"{100 * t1['gate']['tie_share']:.0f}\\% of T1 pairs tie",
        f"entity match has $\\kappa={t1['entity_correct']['kappa']:.2f}$ against AC1 ${t1['entity_correct']['ac1']:.2f}$",
        f"give the same entity label {t1['entity_correct']['po']:.1f}\\% of the time",
        f"observed pairwise agreement is {t1['support_full']['po']:.1f}\\% for full support, "
        f"{t1['support_full_or_partial']['po']:.1f}\\% for full or partial support, "
        f"{t1['date_not_incorrect']['po']:.1f}\\% for date not incorrect, and {t1['gate']['po']:.1f}\\% for the gate; "
        f"in T3 it is {t3['po_key_vs_none']:.1f}\\% for key vs.\\ no effect",
        f"The {t3['coverage']['batches']} batches run cover {t3['coverage']['items']} of "
        f"{t3['coverage']['design_items']:,} designed items",
        f"{t3['coverage']['questions']} questions, {t3['questions_in_benchmark']} of them in the "
        f"{t3['benchmark_questions']}-question benchmark",
        f"{t3['polymarket_share']:.0f}\\% of annotated items are Polymarket",
        f"{min(ranks)}--{max(ranks)} each",
        f"{t3['within_question']['questions']} q",
        f"AC1, key vs.\\ none: {text(t3['ac1_key_vs_none'])} (selected {text(t3['ac1_key_vs_none_selected']['true'])}, "
        f"not selected {text(t3['ac1_key_vs_none_selected']['false'])})",
        f"AC1, direction: Yes {text(ac1['Yes'])}, named outcome {text(ac1['other'])}, No {text(ac1['No'])}",
        f"{t3['coverage']['items']} candidate events of {t3['coverage']['questions']} questions, {t3['raters']} raters",
        f"{ks['selected=False']['key_share']:.0f}\\% of non-selected candidates",
        f"AUC {t3['score_auc']:.2f}", f"only {t3['auc_negatives']} majority-none events",
        f"``toward'' {t3['unrelated_toward_pct']:.0f}\\% of the time",
        f"only {t3['unanimous_none_pct']:.1f}\\% of items",
        f"$+${wn['diff']:.1f} points [{wn['ci'][0]:.1f}, {wn['ci'][1]:.1f}]",
    ])


def model_consistency():
    conf = json.loads((MC / "confusion.json").read_text(encoding="utf-8"))
    rows = [[p["both"], p["a_only"], p["b_only"], p["neither"], p["kappa"]] for p in conf["pairs"].values()]
    rows += [[k, n, 100 * k / (k + n)] for k, n in conf["gemini_vs_others_votes"].values()]
    check_table("tab:model_consistency_confusion (App. K)", APP / "K_model_consistency.tex",
                "tab:model_consistency_confusion", rows)
    log = (MC / "log_paired_report.txt").read_text(encoding="utf-8")
    cont = json.loads((MC / "containment_report.json").read_text(encoding="utf-8"))["contain"]
    rows = []
    for name in ("L2a top-k Jaccard", "L2a Spearman"):
        m = re.search(re.escape(name) + r".*?n=\s*(\d+) cross=([\d.]+) noise=([\d.]+) diff=([-\d.]+) "
                      r"CI\[([-+\d.]+),([-+\d.]+)\]", log)
        assert m and m.group(1) == "20", name
        rows.append([float(x) for x in m.groups()[1:]])
    rows.append([cont["cross"], cont["noise"], cont["diff"], *cont["ci95"]])
    check_table("tab:model_consistency_summary (App. K)", APP / "K_model_consistency.tex",
                "tab:model_consistency_summary", rows)
    ko = json.loads((MC / "key_overlap.json").read_text(encoding="utf-8"))
    chance = json.loads((MC / "chance_baseline.json").read_text(encoding="utf-8"))["mean_random_top5_jaccard"]
    check_text("model-consistency text (App. K)", APP / "K_model_consistency.tex", [
        f"about {chance:.2f} for random selection",
        f"its own rerun ({100 * ko['baseline_gemini_keys_not_in_own_rerun']:.0f}\\%)",
        f"about {100 * cont['cross']:.0f}\\% of the events", f"against {100 * cont['noise']:.0f}\\% between reruns",
    ])


def domain_scores():
    d = J("domain_scores.json")
    rows = [[e["n_questions"]] + [pct(e["avg"][k]) for k in ("acc", "srcp", "ker")] for e in d.values()]
    check_table("tab:domain_scores (App. G)", APP / "G_model_results.tex", "tab:domain_scores", rows)
    a = d["All"]["avg"]
    lo, hi = a["acc_ci"]
    check_text("domain text (App. G)", APP / "G_model_results.tex", [
        f"Acc {pct(a['acc']):.1f} [{pct(lo):.1f}, {pct(hi):.1f}]",
        f"{pct(d['Science & Technology']['avg']['srcp']):.1f} for Science and Technology",
        f"{pct(d['Culture & Entertainment']['avg']['srcp']):.1f} for Culture and Entertainment",
        f"lowest KER ({pct(d['Science & Technology']['avg']['ker']):.1f})",
    ])



def axis_profiles():
    a = J("axis_profiles.json")
    se, nr = a["SE Graph"], a["Near-Res"]
    tau_se = [v for k, v in se["tau"].items() if k != "Acc-Brier"]
    sig = lambda r, ax: {frozenset((t["a"], t["b"])) for t in r["tests"][ax] if t["sig"]}  # noqa: E731
    ker_se = {frozenset((x, y)) for x in ("Gemini 3.1 Pro", "DS V4 Flash", "DS V4 Pro") for y in ("Gemini 3 Flash", "GPT-4o")}
    bad = []
    if se["top"] != {"Acc": "Gemini 3 Flash", "Brier": "DS V4 Flash", "SrcP": "Gemini 3.1 Pro", "KER": "DS V4 Pro"}:
        bad.append(f"SE Graph top models changed: {se['top']}")
    if [se["rank"][ax]["GPT-4o"] for ax in ("Acc", "Brier", "SrcP", "KER")] != [5, 5, 2, 5]:
        bad.append("GPT-4o SE Graph ranks changed")
    if min(tau_se) < -0.4 - 1e-9 or max(tau_se) > 0.4 + 1e-9:
        bad.append(f"SE Graph tau outside [-0.4, 0.4]: {tau_se}")
    if any(r["n_sig"][ax] for r in (se, nr) for ax in ("Acc", "Brier")):
        bad.append("an outcome pair is now significant")
    if sig(se, "KER") != ker_se:
        bad.append("SE Graph KER pairs changed")
    if sig(nr, "SrcP") != {frozenset(("Gemini 3.1 Pro", "DS V4 Flash")), frozenset(("Gemini 3.1 Pro", "DS V4 Pro"))}:
        bad.append("Near-Res SrcP pairs changed")
    if nr["n_sig"]["KER"] != 1:
        bad.append("Near-Res KER pair count changed")
    report("axis profiles (App. G)", bad)
    check_text("axis profiles text (App. G)", APP / "G_model_results.tex", [
        f"Brier and SrcP rankings are nearly reversed ($\\tau = {nr['tau']['Brier-SrcP']:.2f}$)",
        f"KER separates {se['n_sig']['KER']} of the 10 pairs in SE Graph",
    ])
    check_text("axis profiles text (Sec. 5)", SEC / "05_experiments.tex", [
        f"KER differs significantly for {se['n_sig']['KER']} of the 10 model pairs in SE Graph, and SrcP for {nr['n_sig']['SrcP']} in Near-Resolution",
        f"({se['mean']['Acc']['Gemini 3 Flash']:.1f}\\% for Gemini 3 Flash vs.\\ {se['mean']['Acc']['Gemini 3.1 Pro']:.1f}\\% for Gemini 3.1 Pro in SE Graph)",
    ])

def conditional_tests():
    t = J("conditional_tests.json")
    ker = "key_event_recall"
    bad = []
    if any(v["p_within_holm"] < 0.05 for v in t.values()):
        bad.append("a within-question gap is now significant after Holm")
    if not all(v["diff"] > 0 for k, v in t.items() if not k.startswith("structured_scenario")):
        bad.append("a retrieval-condition gap is no longer positive")
    report("conditional tests (Sec. 5)", bad)
    check_text("conditional tests text (Sec. 5)", SEC / "05_experiments.tex", [
        "no gap remains significant after Holm's correction over the six tests",
    ])


def zero_ker():
    z = J("zero_ker.json")
    g, s = z["gate7"], z["sem7"]
    conds = ["structured_scenario", "worldreasoner", "oracle"]
    zp = lambda d: 100 * d["zero"]  # noqa: E731
    rows = [[zp(g[c][k][x]) for c in conds for x in ("C", "I")] for k in (*MODELS, "pooled")]
    check_table("tab:zero_ker (App. G)", APP / "G_model_results.tex", "tab:zero_ker", rows)
    a = J("axis_profiles.json")["SE Graph"]["mean"]["Acc"]
    wr = g["worldreasoner"]
    sem_move = max(abs(zp(g[c]["pooled"][x]) - zp(s[c]["pooled"][x])) for c in conds for x in ("C", "I"))
    cells = [g[c][m][x]["n"] for c in conds for m in MODELS for x in ("C", "I")]
    gaps = [zp(g[c]["pooled"]["I"]) - zp(g[c]["pooled"]["C"]) for c in conds[1:]]
    bad = []
    if not all(9 <= round(x, 1) <= 10 for x in gaps):
        bad.append(f"retrieval I-C zero-share gaps outside 9-10: {gaps}")
    report("zero-KER claims (Sec. 5, App. G)", bad)
    check_text("zero-KER text (Sec. 5)", SEC / "05_experiments.tex", [
        f"In SE Graph, {zp(wr['pooled']['C']):.1f}\\% of correct forecasts recover no key event "
        f"({zp(s['worldreasoner']['pooled']['C']):.1f}\\% under the semantic matcher;",
        f"({zp(wr['Gemini 3 Flash']['C']):.1f}\\% for Gemini 3 Flash vs.\\ {zp(wr['DS V4 Flash']['C']):.1f}\\% "
        f"for DeepSeek V4 Flash, at {a['Gemini 3 Flash']:.1f}\\% vs.\\ {a['DS V4 Flash']:.1f}\\% accuracy",
    ])
    check_text("zero-KER text (App. G)", APP / "G_model_results.tex", [
        f"from {zp(g['structured_scenario']['pooled']['C']):.1f}\\% in Causal Simulation to "
        f"{zp(wr['pooled']['C']):.1f}\\% in SE Graph and {zp(g['oracle']['pooled']['C']):.1f}\\% in Near-Resolution",
        f"({a['Gemini 3 Flash']:.1f}\\% vs.\\ {a['DS V4 Flash']:.1f}\\%), yet {zp(wr['Gemini 3 Flash']['C']):.1f}\\% of Gemini 3 Flash",
        f"against {zp(wr['DS V4 Flash']['C']):.1f}\\% for DeepSeek V4 Flash",
        f"move by at most {sem_move:.1f} points",
        f"Per-model cells contain {min(cells)}--{max(cells)} forecasts, so",
    ])


def type_baselines():
    t = J("type_baselines.json")
    conds = ["vanilla_llm", "search_enabled", "worldreasoner", "oracle"]
    rows = [[r["n"], pct(r["random"]), *(pct(r[c]) for c in conds)]
            for r in [*t["types"].values(), t["all"]]]
    check_table("tab:type_baselines (App. E)", APP / "E_contamination.tex", "tab:type_baselines", rows)
    b = t["types"]["binary"]
    check_text("type baselines text (App. E)", APP / "E_contamination.tex", [
        f"which scores {f1(pct(t['all']['random']))}\\% on these questions",
        f"Vanilla's {f1(pct(b['vanilla_llm']))}\\% is close to always answering No ({f1(pct(b['always_no']))}\\%)",
        f"(median $k = {t['types']['mcq']['options_median']}$)",
        f"Always answering No scores {f1(pct(b['always_no']))}\\% on binary questions.",
    ])


def compute_cost():
    """App. L table and totals, from cost_summary.json (scripts/analysis/compute_cost.py)."""
    main = json.loads((Path(__file__).parent / "cost_summary.json").read_text(encoding="utf-8"))["main"]
    by = {(r["condition"], r["model"]): r for r in main}
    models = ["gemini-3-flash-preview", "gemini-3.1-pro-preview", "gpt-4o-2024-11-20", "deepseek-v4-flash", "deepseek-v4-pro"]
    conds = ["vanilla_llm", "structured_scenario", "search_enabled", "worldreasoner", "oracle", "real_time"]
    bad = [f"{c}/{m}: {by.get((c, m), {}).get('n')} forecasts" for c in conds for m in models
           if by.get((c, m), {}).get("n") != 286]
    report("compute cost cells (App. L)", bad)
    # Cells read "<k tokens>k / <USD>"; rows are checked as cell strings in table order.
    text = (APP / "L_compute_cost.tex").read_text(encoding="utf-8")
    body = text[text.index("\\midrule"):text.index("\\bottomrule")]
    rows = [[c.strip() for c in ln.strip().rstrip("\\").split("&")] for ln in body.splitlines() if "&" in ln]
    expected = [[f"{round((by[c, m]['prompt_tokens_mean'] + by[c, m]['completion_tokens_mean']) / 1000)}k / "
                 f"{by[c, m]['cost_per_forecast_usd']:.2f}" for m in models] for c in conds]
    report("tab:compute_cost (App. L)", [f"row {i}: {r[1:]} vs {e}" for i, (r, e) in enumerate(zip(rows, expected))
                                         if r[1:] != e] + ([] if len(rows) == len(expected) else ["row count"]))
    n, cost, tok = len(main) * 286, sum(r["cost_usd"] for r in main), sum(r["total_tokens"] for r in main)
    check_text("compute cost text (App. L)", APP / "L_compute_cost.tex", [
        f"({n:,} forecasts, one per question, model, and condition; about \\${cost / 1000:.1f}k and {tok / 1e9:.2f}B tokens)",
    ])


if __name__ == "__main__":
    for step in (main_tables, robustness_tables, contamination_tables, annotation_tables, model_consistency,
                 domain_scores, axis_profiles, conditional_tests, zero_ker, type_baselines,
                 compute_cost):
        step()
    print(f"\n{len(FAILS)} failing check(s)" if FAILS else "\nall checks pass")
    sys.exit(1 if FAILS else 0)
