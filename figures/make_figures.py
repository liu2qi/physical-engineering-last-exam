"""Generate Writeup Figures 2 and 3 from real dev-set run data.

Usage:
    python3 figures/make_figures.py [run_summary.json]

Input schema (fill from eval/run.py results.json + run logs; never invent):
    {"models": [{"name": "claude-opus-5-5", "dev_score": 0.0,
                 "mean_cost_usd": 0.0, "mean_turns": 0}],
     "failures": [{"category": "unit error", "count": 0}]}

Without an input file it writes clearly-labelled TEMPLATE figures with no
data points, so the Writeup layout can be checked before the dev run.
Template figures must be replaced before submission.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _svg(title, body, width=960, height=520):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}">'
            f'<rect width="{width}" height="{height}" fill="#ffffff"/>'
            f'<text x="{width//2}" y="36" text-anchor="middle" '
            f'font-family="sans-serif" font-size="20" font-weight="bold">'
            f'{title}</text>{body}</svg>\n')


def _template_note():
    return ('<text x="480" y="260" text-anchor="middle" '
            'font-family="sans-serif" font-size="22" fill="#b00">'
            'TEMPLATE — no dev-set data yet</text>'
            '<text x="480" y="292" text-anchor="middle" '
            'font-family="sans-serif" font-size="15" fill="#555">'
            'Regenerate from eval/run.py results before submitting: '
            'python3 figures/make_figures.py run_summary.json</text>')


def score_cost(models):
    if not models:
        return _svg("Figure 2 — Dev score vs mean cost per task",
                    _template_note())
    max_cost = max(m["mean_cost_usd"] for m in models) or 1.0
    parts = ['<line x1="110" y1="450" x2="900" y2="450" stroke="#333"/>',
             '<line x1="110" y1="70" x2="110" y2="450" stroke="#333"/>',
             '<text x="505" y="492" text-anchor="middle" '
             'font-family="sans-serif" font-size="14">'
             'mean cost per task (USD)</text>',
             '<text x="34" y="260" text-anchor="middle" '
             'font-family="sans-serif" font-size="14" '
             'transform="rotate(-90 34 260)">dev score (0-1)</text>']
    for m in models:
        x = 110 + 760 * m["mean_cost_usd"] / max_cost
        y = 450 - 360 * max(0.0, min(1.0, m["dev_score"]))
        parts.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="8" '
                     f'fill="#3355aa"/>')
        parts.append(f'<text x="{x+14:.0f}" y="{y+5:.0f}" '
                     f'font-family="sans-serif" font-size="14">'
                     f'{m["name"]} ({m["dev_score"]:.3f}, '
                     f'${m["mean_cost_usd"]:.2f})</text>')
    return _svg("Figure 2 — Dev score vs mean cost per task",
                "".join(parts))


def failures(rows):
    if not rows:
        return _svg("Figure 3 — Dev-set failure breakdown",
                    _template_note())
    peak = max(r["count"] for r in rows) or 1
    parts = []
    for i, r in enumerate(rows):
        y = 90 + i * 52
        w = 560 * r["count"] / peak
        parts.append(f'<text x="300" y="{y+20}" text-anchor="end" '
                     f'font-family="sans-serif" font-size="15">'
                     f'{r["category"]}</text>')
        parts.append(f'<rect x="315" y="{y}" width="{w:.0f}" height="30" '
                     f'fill="#aa5533"/>')
        parts.append(f'<text x="{325+w:.0f}" y="{y+20}" '
                     f'font-family="sans-serif" font-size="15">'
                     f'{r["count"]}</text>')
    return _svg("Figure 3 — Dev-set failure breakdown", "".join(parts),
                height=max(520, 130 + 52 * len(rows)))


def main():
    data = {"models": [], "failures": []}
    if len(sys.argv) > 1:
        with open(sys.argv[1]) as fh:
            data = json.load(fh)
    for name, svg in (("score_cost.svg", score_cost(data.get("models"))),
                      ("failure_breakdown.svg",
                       failures(data.get("failures")))):
        with open(os.path.join(HERE, name), "w") as fh:
            fh.write(svg)
        print("wrote", name, "(template)" if not data.get("models")
              and name == "score_cost.svg" else "")


if __name__ == "__main__":
    main()
