"""Compare two or more bench runs: python bench/compare.py results/base results/fixed"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def load(d: str) -> dict:
    return {r["task"]: r for r in json.loads((Path(d) / "results.json").read_text())}


sys.stdout.reconfigure(encoding="utf-8")
runs = {Path(d).name: load(d) for d in sys.argv[1:]}
tasks = sorted(set().union(*[set(r) for r in runs.values()]))
names = list(runs)
print("| task | " + " | ".join(names) + " |")
print("|---|" + "---|" * len(names))
for t in tasks:
    cells = []
    for n in names:
        r = runs[n].get(t)
        cells.append("—" if r is None else f"{'✅' if r['pass'] else '❌'} {r['secs'] / 60:.1f}m")
    print(f"| {t} | " + " | ".join(cells) + " |")
row = []
for n in names:
    rs = list(runs[n].values())
    row.append(f"**{sum(r['pass'] for r in rs)}/{len(rs)}**, median {statistics.median(r['secs'] for r in rs) / 60:.1f}m, "
               f"total {sum(r['secs'] for r in rs) / 60:.0f}m")
print("| **total** | " + " | ".join(row) + " |")
