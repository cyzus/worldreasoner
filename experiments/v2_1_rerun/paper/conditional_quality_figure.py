"""Preview correctness-conditioned quality gaps from saved aggregates.

Run from the repository root:
    .venv/Scripts/python.exe experiments/v2_1_rerun/paper/conditional_quality_figure.py
No model calls; leaves the manuscript unchanged.
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'outputs/figure_candidates'


def main() -> None:
    data = json.loads((ROOT / 'outputs/conditional_tests.json').read_text(encoding='utf-8'))
    OUT.mkdir(parents=True, exist_ok=True)
    groups = [
        ('Key-event recall (KER)', 'key_event_recall', [('structured_scenario', 'Event'), ('worldreasoner', 'SE Event'), ('oracle', 'Near-Res.')]),
        ('Source precision (SrcP)', 'exact_source_precision', [('search_enabled', 'Search-En.'), ('worldreasoner', 'SE Event'), ('oracle', 'Near-Res.')]),
    ]
    with plt.rc_context({'font.size': 8.5, 'pdf.fonttype': 42, 'ps.fonttype': 42}):
        fig, axes = plt.subplots(2, 1, figsize=(3.65, 4.25), sharex=True)
        fig.subplots_adjust(left=0.25, right=0.96, bottom=0.16, top=0.82, hspace=0.65)
        plotted = []
        for ax, (title, metric, rows) in zip(axes, groups):
            ax.set_title(title, loc='left', fontsize=9, fontweight='bold', pad=11)
            ax.axvline(0, color='#929AA4', linewidth=0.8, zorder=0)
            for y, (condition, label) in enumerate(rows):
                row = data[f'{condition}::{metric}']
                pooled, within = 100 * row['diff'], 100 * row['within_diff']
                ax.plot([pooled, within], [y, y], color='#C8CED5', linewidth=1.4, zorder=1)
                ax.plot(pooled, y, 'o', color='#818A96', markerfacecolor='white', markersize=5, markeredgewidth=1.2, zorder=2)
                ax.plot(within, y, 'D', color='#376FA5', markersize=4.6, zorder=3)
                ax.annotate(f'{pooled:+.1f}', (pooled, y), xytext=(0, 6), textcoords='offset points', ha='center', color='#68727F', fontsize=7.5)
                ax.annotate(f'{within:+.1f}', (within, y), xytext=(0, -11), textcoords='offset points', ha='center', color='#285C8E', fontsize=7.5)
                plotted.append({'metric': metric, 'condition': condition, 'pooled_pp': pooled, 'within_pp': within, 'p_within_holm': row['p_within_holm']})
            ax.set_yticks(range(3), [label for _, label in rows])
            ax.set_ylim(2.65, -0.55)
            ax.set_xlim(-1.5, 8)
            ax.spines[['top', 'right', 'left']].set_visible(False)
            ax.spines['bottom'].set_color('#D7DCE2')
            ax.tick_params(axis='y', length=0, pad=7)
            ax.tick_params(axis='x', length=2.5, color='#B2BAC4')
            ax.set_xticks([0, 2, 4, 6, 8])
        axes[1].set_xlabel('Correct minus incorrect (percentage points)', fontsize=8, labelpad=7)
        fig.legend([Line2D([], [], marker='o', color='#818A96', markerfacecolor='white', linestyle='None'), Line2D([], [], marker='D', color='#376FA5', linestyle='None')], ['Pooled', 'Within question'], loc='upper center', ncol=2, frameon=False, bbox_to_anchor=(0.57, 1), fontsize=8.5)
        for ext in ['pdf', 'png']:
            kwargs = {'metadata': {'CreationDate': None, 'ModDate': None}} if ext == 'pdf' else {'dpi': 240}
            fig.savefig(OUT / f'conditional_quality.{ext}', bbox_inches='tight', **kwargs)
        plt.close(fig)
    (OUT / 'conditional_quality_data.json').write_text(json.dumps(plotted, indent=2), encoding='utf-8')
    (OUT / 'conditional_quality_caption.txt').write_text('Correctness-conditioned quality gaps across five models. Positive values indicate higher scores for correct forecasts. Pooled gaps compare all eligible correct and incorrect forecasts; within-question gaps average comparisons over questions containing both. Lines connect the two estimates, not confidence intervals. All six within-question tests have Holm-adjusted p > 0.05. Values use unrounded saved estimates; they can differ by 0.1 point from subtraction of the rounded means in the original table.', encoding='utf-8')
    print(OUT / 'conditional_quality.pdf')


if __name__ == '__main__':
    main()

