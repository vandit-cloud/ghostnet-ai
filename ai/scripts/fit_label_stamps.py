"""Fit the labelling screen's "stamp" box sizes from the TRAIN split.

    python ai/scripts/fit_label_stamps.py

A stamp is a box of the class's median width and height, dropped centred on
the reviewer's click. The SAM click probe (ai/experiments/sam-click-probe/
notes.md) found it beats SAM for ghost_pot 0.531 vs 0.229 usable -- but it
measured with the TEST split's own median, which a tool must never use. This
fits the same statistic on train, so the frozen test split stays unseen.

Sizes are frame fractions (YOLO-normalised), so one stamp serves every frame
size. Writes ai/configs/label_stamps.json, which the backend reads.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

TRAIN_LABELS = Path("E:/New folder/ai/data/processed/train/labels")
OUT = Path(__file__).resolve().parents[1] / "configs" / "label_stamps.json"
NAMES = {0: "wreck", 1: "plane", 2: "debris", 3: "ghost_pot", 4: "ghost_net"}


def main() -> int:
    per_class: dict[int, list[tuple[float, float]]] = defaultdict(list)
    files = sorted(TRAIN_LABELS.glob("*.txt"))
    for lf in files:
        for line in lf.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 5:
                per_class[int(parts[0])].append((float(parts[3]), float(parts[4])))
    stamps = {
        NAMES[c]: {"w_frac": round(statistics.median(w for w, _ in v), 5),
                   "h_frac": round(statistics.median(h for _, h in v), 5),
                   "n_boxes": len(v)}
        for c, v in sorted(per_class.items()) if c in NAMES
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source": "median box size per class over the TRAIN split label files",
        "label_files": len(files),
        "stamps": stamps,
    }, indent=2) + "\n", encoding="utf-8")
    for name, s in stamps.items():
        print(f"  {name:<10} {s['w_frac']:.4f} x {s['h_frac']:.4f}   n={s['n_boxes']}")
    print(f"  written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
