"""Render the paper's knowledge-cutoff probe heatmap from saved aggregates.

python cutoff_probe_figure.py --input outputs/cutoff_probe.json --out outputs/figure_candidates
Requires matplotlib; no model calls.
"""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path(__file__).parent / 'outputs/cutoff_probe.json')
    parser.add_argument('--out', type=Path, default=Path(__file__).parent / 'outputs/figure_candidates')
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding='utf-8'))
    models = ['Gemini 3 Flash', 'Gemini 3.1 Pro', 'DeepSeek V4 Flash', 'DeepSeek V4 Pro', 'GPT-4o']
    quarters = list(data['models'][models[0]])
    cutoffs = ['2025-01', '2025-01', '2025-05', '2025-05', '2023-10']
    values = [[data['models'][m.replace('DeepSeek', 'DS')][q]['hit_pct'] for q in quarters] for m in models]
    with plt.rc_context({'font.size': 9, 'pdf.fonttype': 42, 'ps.fonttype': 42}):
        fig, ax = plt.subplots(figsize=(7.1, 2.85))
        fig.subplots_adjust(left=0.27, right=0.94, top=0.80, bottom=0.25)
        plot = ax.imshow(values, cmap='Blues', vmin=0, vmax=100, aspect='auto')
        ax.set_yticks(range(5), [f'{m}  ({c})' for m,c in zip(models,cutoffs)], fontsize=8)
        ax.set_xticks(range(8), [q[:4]+'\n'+q[4:] for q in quarters], fontsize=8)
        ax.tick_params(length=0, pad=7)
        for y in range(5):
            for x in range(8):
                ax.text(x,y,f'{values[y][x]:.0f}',ha='center',va='center',fontsize=9,color='white' if values[y][x]>=55 else '#263D53')
                ax.add_patch(Rectangle((x-.5,y-.5),1,1,fill=False,edgecolor='white',linewidth=1))
        for y,x in enumerate([3,3,4,4]):
            ax.add_patch(Rectangle((x-.46,y-.44),.92,.88,fill=False,edgecolor='#CA7C27',linewidth=1.5))
        for spine in ax.spines.values():
            spine.set_visible(False)
        fig.text(.27,.91,'Event-date identification rate (%)',fontsize=10,fontweight='bold')
        fig.text(.27,.83,'Orange outline: quarter containing the stated cutoff',fontsize=8,color='#99601F')
        fig.text(.03,.20,'Model (stated cutoff)',fontsize=8,color='#58616D')
        cax=fig.add_axes([.965,.25,.012,.55])
        bar=fig.colorbar(plot,cax=cax,ticks=[0,50,100])
        bar.ax.tick_params(labelsize=7,length=2)
        bar.outline.set_visible(False)
        args.out.mkdir(parents=True,exist_ok=True)
        fig.savefig(args.out/'cutoff_probe_heatmap.pdf',bbox_inches='tight',metadata={'CreationDate':None,'ModDate':None})
        fig.savefig(args.out/'cutoff_probe_heatmap.png',bbox_inches='tight',dpi=220)
        plt.close(fig)
    (args.out/'cutoff_probe_heatmap_data.json').write_text(json.dumps(data,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()

