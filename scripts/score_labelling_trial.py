"""Score the hand-vs-tool labelling trial: speed AND accuracy against the expert labels.

    E:/ghostnet-docker-demo/app/backend/.venv/Scripts/python.exe scripts/score_labelling_trial.py

Reads the beta DB (ghostnet_beta) and ai/experiments/labelling-trial/manifest.json,
writes results.json + per_frame.csv next to the manifest, prints a summary.

Rules, fixed before looking at the numbers:
* One save per frame. Speed uses the FIRST save (first-pass labelling time);
  accuracy uses the LAST save (the labeller's final answer). Re-saves are
  reported, not hidden.
* Boxes (wreck, plane, debris, ghost_pot): greedy one-to-one match against the
  expert boxes at IoU >= 0.5, class must agree. A box matched at IoU >= 0.5
  with the WRONG class is counted separately as a class confusion.
* Nets: the experts drew boxes, the labeller painted pixels, so they are not
  comparable by IoU. A net expert box counts as "covered" when >= 1% of its
  pixels are painted; painted blobs touching no expert net box are "extra".
  Net numbers are indicative only (3 frames per side).
"""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np
import psycopg

ROOT = Path(__file__).resolve().parents[1]
TRIAL = ROOT / "ai" / "experiments" / "labelling-trial"
UPLOADS = Path("E:/ghostnet-docker-demo/app/backend/uploads")
DSN = "postgresql://ghostnet:ghostnet@localhost:5432/ghostnet_beta"
IOU_MATCH = 0.5
NET_COVER = 0.01


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match(gt: list[tuple[str, list]], pred: list[tuple[str, list]]) -> dict:
    """Greedy one-to-one by IoU. Returns tp / class-confused / fn / fp counts per class."""
    pairs = sorted(((iou(g[1], p[1]), gi, pi) for gi, g in enumerate(gt) for pi, p in enumerate(pred)), reverse=True)
    used_g, used_p, out = set(), set(), defaultdict(Counter)
    for v, gi, pi in pairs:
        if v < IOU_MATCH or gi in used_g or pi in used_p:
            continue
        used_g.add(gi)
        used_p.add(pi)
        gcls, pcls = gt[gi][0], pred[pi][0]
        out[gcls]["tp" if gcls == pcls else "confused"] += 1
        if gcls == pcls:
            out[gcls]["iou_sum"] += v
    for gi, g in enumerate(gt):
        if gi not in used_g:
            out[g[0]]["fn"] += 1
    for pi, p in enumerate(pred):
        if pi not in used_p:
            out[p[0]]["fp"] += 1
    return out


def main() -> int:
    manifest = json.loads((TRIAL / "manifest.json").read_text(encoding="utf-8"))
    frames = [f for fs in manifest["sets"].values() for f in fs]

    with psycopg.connect(DSN) as conn:
        file_to_frame = dict(conn.execute("select file_id::text, id::text from sonar_frames").fetchall())
        rows = conn.execute(
            "select id::text, frame_id::text, mode, started_at, finished_at, created_at, net_mask_reference "
            "from labelling_sessions order by created_at").fetchall()
        labels = defaultdict(list)
        for sid, cls, x1, y1, x2, y2, src in conn.execute(
                "select session_id::text, label_class, x1, y1, x2, y2, source from frame_labels").fetchall():
            labels[sid].append((cls, [x1, y1, x2, y2], src))

    sessions = defaultdict(list)
    for sid, fid, mode, st, fin, created, mref in rows:
        sessions[fid].append({"id": sid, "mode": mode, "secs": (fin - st).total_seconds(), "mask": mref})

    per_frame, unsaved = [], []
    agg = {k: defaultdict(Counter) for k in manifest["sets"]}
    for f in frames:
        fid = file_to_frame.get(f["survey_file_id"])
        ss = sessions.get(fid, [])
        if not ss:
            unsaved.append({"set": f["trial_set"], "bucket": f["bucket"], "stem": f["stem"]})
            continue
        first, last = ss[0], ss[-1]
        img = cv2.imread(f["image"], cv2.IMREAD_GRAYSCALE)
        h, w = img.shape
        gt = [(g["class"], [(g["cxcywh"][0] - g["cxcywh"][2] / 2) * w, (g["cxcywh"][1] - g["cxcywh"][3] / 2) * h,
                            (g["cxcywh"][0] + g["cxcywh"][2] / 2) * w, (g["cxcywh"][1] + g["cxcywh"][3] / 2) * h])
              for g in f["gt_yolo"]]
        mine = labels[last["id"]]
        res = match([g for g in gt if g[0] != "ghost_net"], [(c, b) for c, b, _ in mine if c != "ghost_net"])

        net_gt = [g[1] for g in gt if g[0] == "ghost_net"]
        net_cov = net_extra = 0
        if last["mask"]:
            m = cv2.imread(str(UPLOADS / last["mask"]), cv2.IMREAD_GRAYSCALE) > 0
            for b in net_gt:
                x1, y1, x2, y2 = (int(round(v)) for v in b)
                patch = m[max(0, y1):y2, max(0, x1):x2]
                net_cov += int(patch.size > 0 and patch.mean() >= NET_COVER)
            for c, b, _ in mine:
                if c == "ghost_net" and not any(iou(b, g) > 0 or (b[0] < g[2] and g[0] < b[2] and b[1] < g[3] and g[1] < b[3]) for g in net_gt):
                    net_extra += 1
        res["ghost_net"]["gt"] += len(net_gt)
        res["ghost_net"]["covered"] += net_cov
        res["ghost_net"]["extra_blobs"] += net_extra

        for cls, c in res.items():
            agg[f["trial_set"]][cls].update(c)
        sources = Counter(src for _, _, src in mine)
        per_frame.append({
            "set": f["trial_set"], "mode": first["mode"], "bucket": f["bucket"], "stem": f["stem"],
            "saves": len(ss), "first_secs": round(first["secs"], 1), "all_secs": round(sum(s["secs"] for s in ss), 1),
            "n_gt": len(gt), "n_mine": len(mine),
            "tp": sum(c["tp"] for k, c in res.items() if k != "ghost_net"),
            "fn": sum(c["fn"] for k, c in res.items() if k != "ghost_net"),
            "fp": sum(c["fp"] for k, c in res.items() if k != "ghost_net"),
            "confused": sum(c["confused"] for c in res.values()),
            "net_covered": f"{net_cov}/{len(net_gt)}" if net_gt else "",
            "sources": dict(sources),
        })

    summary = {}
    for key in sorted(manifest["sets"]):
        pf = [p for p in per_frame if p["set"] == key]
        if not pf:
            continue
        secs = [p["first_secs"] for p in pf]
        boxes = sum(p["n_mine"] for p in pf)
        tot = Counter()
        for cls, c in agg[key].items():
            if cls != "ghost_net":
                tot.update(c)
        n_gt = tot["tp"] + tot["confused"] + tot["fn"]
        n_pred = tot["tp"] + tot["confused"] + tot["fp"]
        summary[key] = {
            "mode": pf[0]["mode"] if pf else None,
            "frames_saved": len(pf),
            "resaved_frames": sum(1 for p in pf if p["saves"] > 1),
            "median_secs_per_frame": round(statistics.median(secs), 1) if secs else None,
            "total_minutes_first_pass": round(sum(secs) / 60, 1),
            "secs_per_label": round(sum(secs) / boxes, 1) if boxes else None,
            "box_recall": round(tot["tp"] / n_gt, 3) if n_gt else None,
            "box_precision": round(tot["tp"] / n_pred, 3) if n_pred else None,
            "mean_iou_of_matches": round(tot["iou_sum"] / tot["tp"], 3) if tot["tp"] else None,
            "class_confusions": tot["confused"],
            "per_class": {cls: {k: (round(v, 3) if isinstance(v, float) else v) for k, v in c.items()}
                          for cls, c in sorted(agg[key].items())},
            "median_secs_by_class": {b: round(statistics.median([p["first_secs"] for p in pf if p["bucket"] == b]), 1)
                                     for b in sorted({p["bucket"] for p in pf})},
        }

    # Set B ran while sam_autofill() raised, so every wreck click failed (13/13
    # returned 501 in the backend log) and 15 of 24 frames were saved empty.
    # Kept for the record, never compared: the tool-side result is set C.
    for key in summary:
        summary[key]["excluded"] = key == "B"
    out = {"rules": __doc__.split("Rules, fixed before looking at the numbers:")[1].strip(),
           "summary": summary, "unsaved": unsaved, "per_frame": per_frame}
    (TRIAL / "results.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    with open(TRIAL / "per_frame.csv", "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(per_frame[0]))
        wr.writeheader()
        wr.writerows(per_frame)

    print(json.dumps(summary, indent=2))
    print("unsaved:", unsaved)
    print(f"written: {TRIAL / 'results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
