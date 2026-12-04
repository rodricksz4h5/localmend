"""Draw docs/logo.svg: the terminal banner (src/localmend/banner.py) as shapes.

The block and box-drawing characters are drawn as rectangles and lines instead of text, so
the logo looks the same whatever fonts the viewer has. Usage: python docs/make_logo.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from localmend.banner import ART, TAGLINE  # noqa: E402

CW, CH = 10, 20          # character cell, like a terminal (1:2)
PAD_X, PAD_Y = 36, 30
D, SW = 2.6, 1.5         # gap between the two strokes of a double line, stroke width
MAROON = "#4a1520"
BG = "#0c0c0c"
DIM = "#7d8590"


def segs(ch: str, x0: float, y0: float) -> list[tuple[float, float, float, float]]:
    x1, y1 = x0 + CW, y0 + CH
    cx, cy = x0 + CW / 2, y0 + CH / 2
    a, b = cx - D, cx + D       # vertical strokes
    p, q = cy - D, cy + D       # horizontal strokes
    return {
        "═": [(x0, p, x1, p), (x0, q, x1, q)],
        "║": [(a, y0, a, y1), (b, y0, b, y1)],
        "╗": [(x0, p, b, p), (b, p, b, y1), (x0, q, a, q), (a, q, a, y1)],
        "╔": [(a, p, x1, p), (a, p, a, y1), (b, q, x1, q), (b, q, b, y1)],
        "╝": [(x0, q, b, q), (b, y0, b, q), (x0, p, a, p), (a, y0, a, p)],
        "╚": [(a, y0, a, q), (a, q, x1, q), (b, y0, b, p), (b, p, x1, p)],
    }.get(ch, [])


def main(out: str = str(Path(__file__).with_name("logo.svg"))) -> None:
    cols = max(len(r) for r in ART)
    w = PAD_X * 2 + cols * CW
    h = PAD_Y * 2 + len(ART) * CH + 34
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
             f'role="img" aria-label="localmend">',
             f'<rect width="{w}" height="{h}" rx="12" fill="{BG}"/>',
             f'<g fill="{MAROON}" shape-rendering="crispEdges">']
    lines = []
    for r, row in enumerate(ART):
        y = PAD_Y + r * CH
        c = 0
        while c < len(row):
            if row[c] == "█":           # merge a run of full blocks into one rectangle
                s = c
                while c < len(row) and row[c] == "█":
                    c += 1
                parts.append(f'<rect x="{PAD_X + s * CW}" y="{y}" width="{(c - s) * CW}" height="{CH}"/>')
                continue
            lines += segs(row[c], PAD_X + c * CW, y)
            c += 1
    parts.append("</g>")
    d = " ".join(f"M{x1:g} {y1:g}L{x2:g} {y2:g}" for x1, y1, x2, y2 in lines)
    parts.append(f'<path d="{d}" stroke="{MAROON}" stroke-width="{SW}" stroke-linecap="square" fill="none"/>')
    ty = PAD_Y + len(ART) * CH + 28
    parts.append(f'<text x="{PAD_X}" y="{ty}" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" '
                 f'font-size="15" fill="{DIM}">{TAGLINE}</text>')
    parts.append("</svg>")
    Path(out).write_text("\n".join(parts) + "\n", encoding="utf-8")
    print(f"wrote {out} ({w}x{h})")


if __name__ == "__main__":
    main(*sys.argv[1:])
