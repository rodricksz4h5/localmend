"""Draw docs/demo.svg: real `localagent doctor` output for a trace, plus the measured
Claude Code results. Usage: python docs/make_demo.py TRACE.jsonl [docs/demo.svg]

The numbers in RESULTS are copied from the README's Claude Code table (15 tasks,
Qwen3.5-4B on llama.cpp, Intel iGPU laptop); update both together.
"""
from __future__ import annotations

import sys
import textwrap
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from localagent.doctor import diagnose, load  # noqa: E402

RESULTS = [  # label, minutes (None = does not run), note
    ("Claude Code -> llama.cpp", None, "every request fails"),
    ("+ localagent, sysmerge only", 84, "15/15 passed (1 run)"),
    ("+ prefix", 52, "27/30 passed (2 runs)"),
    ("+ prefix + verify (default)", 78, "29/30 passed (2 runs)"),
]

COLS, CH, LH, PAD = 100, 7.25, 18, 20  # wrap width, char width, line height, padding (px)
FONT = "ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace"
C = {"bg": "#0d1117", "panel": "#161b22", "text": "#c9d1d9", "dim": "#8b949e", "problem": "#f0883e",
     "fix": "#3fb950", "ok": "#58a6ff", "bar": "#3fb950", "bad": "#f85149", "frame": "#30363d"}


def color(line: str) -> str:
    s = line.lstrip()
    if s.startswith("PROBLEM"):
        return C["problem"]
    if s.startswith("fix:"):
        return C["fix"]
    if s.startswith("ok "):
        return C["ok"]
    if s.startswith("(") or s.startswith("changing parts") or s.startswith("fixes active"):
        return C["dim"]
    return C["text"]


def render(lines: list[str]) -> str:
    rows: list[tuple[str, str]] = [("$ localagent doctor trace.jsonl", C["dim"])]
    for line in lines:
        indent = len(line) - len(line.lstrip())
        for i, part in enumerate(textwrap.wrap(line.strip(), COLS - indent - 2) or [""]):
            rows.append((" " * indent + ("  " if i else "") + part, color(line)))
    width = int(COLS * CH + 2 * PAD)
    term_h = 34 + len(rows) * LH + PAD
    bars_top = term_h + 30
    bar_h, gap = 22, 12
    height = bars_top + 28 + len(RESULTS) * (bar_h + gap) + PAD
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="{FONT}" font-size="12.5">',
           f'<rect width="100%" height="100%" rx="10" fill="{C["bg"]}"/>',
           f'<rect x="0.5" y="0.5" width="{width - 1}" height="{term_h}" rx="10" fill="{C["panel"]}" stroke="{C["frame"]}"/>']
    for i, col in enumerate(("#ff5f56", "#ffbd2e", "#27c93f")):
        out.append(f'<circle cx="{PAD + i * 18}" cy="17" r="5.5" fill="{col}"/>')
    for i, (text, col) in enumerate(rows):
        y = 34 + PAD / 2 + i * LH + 10
        out.append(f'<text x="{PAD}" y="{y:.0f}" fill="{col}" xml:space="preserve">{escape(text)}</text>')
    out.append(f'<text x="{PAD}" y="{bars_top + 8}" fill="{C["text"]}" font-weight="bold">'
               f'15 coding tasks with Claude Code, Qwen3.5-4B, laptop iGPU (lower is better)</text>')
    label_w, scale = 230, (width - 2 * PAD - 230 - 200) / max(m for _, m, _ in RESULTS if m)
    for i, (label, mins, note) in enumerate(RESULTS):
        y = bars_top + 24 + i * (bar_h + gap)
        out.append(f'<text x="{PAD}" y="{y + 15}" fill="{C["text"]}">{escape(label)}</text>')
        x = PAD + label_w
        if mins is None:
            out.append(f'<text x="{x}" y="{y + 15}" fill="{C["bad"]}">does not run: {escape(note)}</text>')
            continue
        w = mins * scale
        out.append(f'<rect x="{x}" y="{y}" width="{w:.0f}" height="{bar_h}" rx="3" fill="{C["bar"]}" '
                   f'fill-opacity="{0.55 if label.startswith("+ localagent") else 0.9}"/>')
        out.append(f'<text x="{x + w + 8:.0f}" y="{y + 15}" fill="{C["text"]}">{mins} min  '
                   f'<tspan fill="{C["dim"]}">{escape(note)}</tspan></text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    trace = sys.argv[1]
    dest = Path(sys.argv[2] if len(sys.argv) > 2 else Path(__file__).with_name("demo.svg"))
    dest.write_text(render(diagnose(load(trace))), encoding="utf-8")
    print(f"wrote {dest}")
