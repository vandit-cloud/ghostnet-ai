"""Can a reviewer outline an object with one click? SAM against our own labels.

    python ai/scripts/sam_click_probe.py --model sam2.1_b.pt
    python ai/scripts/sam_click_probe.py --model mobile_sam.pt --limit 200

Why this exists
---------------
Hand annotation cost hours for a few hundred boxes. The beta reviewed-learning
branch wants a labelling screen where the model pre-draws what it can, and the
reviewer fills the gaps. For the gaps, "click once and SAM draws the outline" is
the obvious tool -- but SAM was trained on photographs, not side-scan sonar,
so whether it works here is a measurement, not an assumption.

The click is SIMULATED from labels we already trust:

  boxes    the frozen test split (wreck, debris, ghost_pot). One click at the
           box centre -- what a reviewer would do. Scored by IoU between the
           mask's bounding box and the ground-truth box.
  nets     the 425 hand-drawn bead-chain polygons over 73 chips. One click at
           the polygon's most interior point, and three clicks spread along
           its long axis. Scored by mask IoU against the polygon.

Pass rules, fixed BEFORE any number was seen:

  usable           IoU >= 0.5   (reviewer nudges it)
  accept-as-is     IoU >= 0.7   (reviewer just presses accept)
  worth building   SAM must beat a fixed-size box of the class's median size
                   centred on the same click. A click-centred median box gets
                   the click for free; if SAM cannot beat it, SAM adds nothing.

SAM outlines the bright object tightly; our annotators boxed it with a margin.
So a second score widens SAM's box by a per-class margin fitted on the VAL
split and applied unchanged to test. Routing asks whether SAM swallowing the
frame, or SAM's own score, could decide which outlines to trust without a human.

`plane` (nine test boxes) and box-labelled `ghost_net` are skipped: the first is
too small to quote, the second is scored on its polygons instead.

What it does NOT do
-------------------
It changes no labels and trains nothing. Clicks at the exact box centre are
kinder than a real reviewer's, so treat these figures as an upper bound on
click accuracy, not a promise.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

DATA = Path("E:/New folder/ai/data")
BOX_DIR = DATA / "processed" / "test"
NET_DIR = DATA / "annotate" / "ghost_net_seg" / "images"
OUT = Path(__file__).resolve().parents[1] / "experiments" / "sam-click-probe"

BOX_CLASSES = {0: "wreck", 2: "debris", 3: "ghost_pot"}
# Same buckets as recall_by_size.py, so the two tables line up.
SIZE_BUCKETS = [(0.0, 0.002, "<0.2%"), (0.002, 0.005, "0.2-0.5%"),
                (0.005, 0.02, "0.5-2%"), (0.02, 1.01, ">2%")]


def size_bucket(area_frac: float) -> str:
    for lo, hi, name in SIZE_BUCKETS:
        if lo <= area_frac < hi:
            return name
    return SIZE_BUCKETS[-1][2]


def box_iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def mask_box(mask: np.ndarray):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return (float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1))


def masks_of(result, shape) -> tuple[list[np.ndarray], list[float]]:
    """SAM's masks at the original image size, one per prompt, and SAM's own score for each."""
    if result.masks is None:
        return [], []
    out = []
    for m in result.masks.data.cpu().numpy():
        if m.shape != shape:
            m = cv2.resize(m.astype(np.uint8), (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST)
        out.append(m > 0.5)
    conf = result.boxes.conf.cpu().tolist() if result.boxes is not None else [float("nan")] * len(out)
    return out, conf


def interior_point(mask: np.ndarray):
    """The pixel deepest inside the mask -- where a reviewer would click a thin chain."""
    dist = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    y, x = np.unravel_index(int(dist.argmax()), dist.shape)
    return [float(x), float(y)]


def axis_points(mask: np.ndarray, n: int = 3):
    """n clicks spread along the mask's long axis, each snapped onto the mask."""
    ys, xs = np.nonzero(mask)
    pts = np.stack([xs, ys], 1).astype(np.float64)
    centre = pts.mean(0)
    _, _, vt = np.linalg.svd(pts - centre, full_matrices=False)
    proj = (pts - centre) @ vt[0]
    chosen = []
    for q in np.linspace(0.2, 0.8, n):
        target = np.quantile(proj, q)
        i = int(np.abs(proj - target).argmin())
        chosen.append([float(pts[i, 0]), float(pts[i, 1])])
    return chosen


def summarise(rows, key):
    groups = defaultdict(list)
    for r in rows:
        groups[r[key]].append(r)
    out = {}
    for name, rs in sorted(groups.items()):
        sam = [r["iou"] for r in rs]
        entry = {
            "n": len(rs),
            "median_iou": round(statistics.median(sam), 3),
            "usable_ge_0.5": round(sum(i >= 0.5 for i in sam) / len(rs), 3),
            "accept_ge_0.7": round(sum(i >= 0.7 for i in sam) / len(rs), 3),
        }
        if "baseline_iou" in rs[0]:
            base = [r["baseline_iou"] for r in rs]
            entry["baseline_usable_ge_0.5"] = round(sum(i >= 0.5 for i in base) / len(rs), 3)
            entry["baseline_median_iou"] = round(statistics.median(base), 3)
        out[name] = entry
    return out


def run_boxes(model, limit, split_dir=BOX_DIR):
    label_files = sorted((split_dir / "labels").glob("*.txt"))
    per_class = defaultdict(list)
    work = []
    for lf in label_files:
        rows = [l.split() for l in lf.read_text().splitlines() if l.strip()]
        rows = [r for r in rows if int(r[0]) in BOX_CLASSES]
        if rows:
            work.append((lf, rows))
            for r in rows:
                per_class[int(r[0])].append((float(r[3]), float(r[4])))
    # The baseline box: each class's median width and height, as a frame fraction.
    median_wh = {c: (statistics.median(w for w, _ in v), statistics.median(h for _, h in v))
                 for c, v in per_class.items()}
    if limit:
        work = work[:limit]

    results, times = [], []
    for lf, rows in work:
        img_path = next((split_dir / "images").glob(lf.stem + ".*"))
        img = cv2.imread(str(img_path))
        h, w = img.shape[:2]
        gts, clicks = [], []
        for r in rows:
            cx, cy, bw, bh = (float(v) for v in r[1:5])
            gts.append((int(r[0]), ((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h), bw * bh))
            clicks.append([cx * w, cy * h])
        t = time.perf_counter()
        res = model(img, points=clicks, labels=[1] * len(clicks), verbose=False)[0]
        times.append(time.perf_counter() - t)
        masks, confs = masks_of(res, (h, w))
        for i, (cls, gt, area) in enumerate(gts):
            mb = mask_box(masks[i]) if i < len(masks) else None
            mw, mh = median_wh[cls]
            cx, cy = clicks[i]
            base = (cx - mw * w / 2, cy - mh * h / 2, cx + mw * w / 2, cy + mh * h / 2)
            results.append({
                "image": lf.stem, "class": BOX_CLASSES[cls], "size": size_bucket(area),
                "iou": box_iou(mb, gt) if mb else 0.0,
                "baseline_iou": box_iou(base, gt),
                "mask_area_frac": float(masks[i].mean()) if i < len(masks) else 0.0,
                "sam_conf": confs[i] if i < len(confs) else 0.0,
                "sam_box": mb, "gt_box": gt,
            })
    return results, times


def fit_margin(val_rows):
    """How much larger a hand-drawn box is than SAM's outline, per class, from VAL only.

    SAM outlines the bright object tightly; our annotators boxed it with a
    margin. Scoring SAM's raw box against a loose label punishes precision, so
    the margin is learned on val and applied unchanged on test.
    """
    scales = {}
    for cls in BOX_CLASSES.values():
        ws, hs = [], []
        for r in val_rows:
            if r["class"] != cls or not r["sam_box"] or r["iou"] < 0.1 or r["mask_area_frac"] > 0.5:
                continue
            sb, gb = r["sam_box"], r["gt_box"]
            ws.append((gb[2] - gb[0]) / max(sb[2] - sb[0], 1.0))
            hs.append((gb[3] - gb[1]) / max(sb[3] - sb[1], 1.0))
        scales[cls] = (statistics.median(ws), statistics.median(hs)) if ws else (1.0, 1.0)
    return scales


def apply_margin(rows, scales):
    for r in rows:
        sb = r["sam_box"]
        if not sb:
            r["padded_iou"] = 0.0
            continue
        sx, sy = scales[r["class"]]
        cx, cy = (sb[0] + sb[2]) / 2, (sb[1] + sb[3]) / 2
        hw, hh = (sb[2] - sb[0]) * sx / 2, (sb[3] - sb[1]) * sy / 2
        r["padded_iou"] = box_iou((cx - hw, cy - hh, cx + hw, cy + hh), r["gt_box"])


def routing(rows, iou_key):
    """Could a rule decide, without a human, which SAM outlines to trust?

    Two signals a labelling screen has at click time: whether SAM swallowed the
    frame (mask over half the image), and SAM's own score.
    """
    sane = [r for r in rows if r["mask_area_frac"] <= 0.5]
    out = {"whole_frame_rate": round(1 - len(sane) / len(rows), 3) if rows else None}
    if len(sane) >= 30:
        cuts = statistics.quantiles([r["sam_conf"] for r in sane], n=3)
        for name, lo, hi in (("low", -1, cuts[0]), ("mid", cuts[0], cuts[1]), ("high", cuts[1], 2)):
            rs = [r for r in sane if lo < r["sam_conf"] <= hi]
            if rs:
                out[f"conf_{name}"] = {"n": len(rs), "conf_upto": round(min(hi, 1.0), 3),
                                       "usable_ge_0.5": round(sum(r[iou_key] >= 0.5 for r in rs) / len(rs), 3)}
    return out


def polygon_mask(points, shape):
    m = np.zeros(shape, np.uint8)
    cv2.fillPoly(m, [np.round(np.array(points)).astype(np.int32)], 1)
    return m.astype(bool)


def run_nets(model, limit):
    jsons = sorted(NET_DIR.glob("*.json"))
    if limit:
        jsons = jsons[:limit]
    results, times = [], []
    for jf in jsons:
        d = json.loads(jf.read_text())
        img = cv2.imread(str(NET_DIR / d["imagePath"]))
        h, w = img.shape[:2]
        gts = [polygon_mask(s["points"], (h, w)) for s in d["shapes"] if s["shape_type"] == "polygon"]
        gts = [g for g in gts if g.sum() > 0]
        if not gts:
            continue
        for variant in ("1-click", "3-click"):
            if variant == "1-click":
                prompts = {"points": [interior_point(g) for g in gts], "labels": [1] * len(gts)}
            else:
                prompts = {"points": [axis_points(g) for g in gts], "labels": [[1, 1, 1]] * len(gts)}
            t = time.perf_counter()
            res = model(img, verbose=False, **prompts)[0]
            times.append(time.perf_counter() - t)
            masks, confs = masks_of(res, (h, w))
            for i, g in enumerate(gts):
                m = masks[i] if i < len(masks) else np.zeros_like(g)
                inter = np.logical_and(m, g).sum()
                union = np.logical_or(m, g).sum()
                mb, gb = mask_box(m), mask_box(g)
                results.append({
                    "image": jf.stem, "variant": variant,
                    "iou": float(inter / union) if union else 0.0,
                    "box_iou": box_iou(mb, gb) if mb else 0.0,
                    "mask_area_frac": float(m.mean()),
                    "gt_area_frac": float(g.mean()),
                    "sam_conf": confs[i] if i < len(confs) else 0.0,
                })
    return results, times


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", default="sam2.1_b.pt", help="any Ultralytics SAM weight")
    ap.add_argument("--weights-dir", default=str(OUT / "weights"))
    ap.add_argument("--limit", type=int, default=0, help="first N images per task (0 = all)")
    args = ap.parse_args()

    from ultralytics import SAM

    model = SAM(str(Path(args.weights_dir) / args.model))
    val_rows, _ = run_boxes(model, args.limit, DATA / "processed" / "val")
    scales = fit_margin(val_rows)
    box_rows, box_t = run_boxes(model, args.limit)
    apply_margin(box_rows, scales)
    net_rows, net_t = run_nets(model, args.limit)

    for r in net_rows:
        r["class"] = "ghost_net"
    report = {
        "model": args.model,
        "boxes_by_class": summarise(box_rows, "class"),
        "boxes_by_class_and_size": {
            c: summarise([r for r in box_rows if r["class"] == c], "size") for c in BOX_CLASSES.values()
        },
        "margin_fitted_on_val": {c: [round(v, 2) for v in s] for c, s in scales.items()},
        "boxes_with_val_margin_by_class": summarise([dict(r, iou=r["padded_iou"]) for r in box_rows], "class"),
        "boxes_with_val_margin_by_class_and_size": {
            c: summarise([dict(r, iou=r["padded_iou"]) for r in box_rows if r["class"] == c], "size")
            for c in BOX_CLASSES.values()
        },
        "boxes_routing": {c: routing([r for r in box_rows if r["class"] == c], "padded_iou")
                          for c in BOX_CLASSES.values()},
        "nets_by_variant": summarise(net_rows, "variant"),
        "nets_routing": {v: routing([dict(r, iou=r["box_iou"]) for r in net_rows if r["variant"] == v], "iou")
                         for v in ("1-click", "3-click")},
        "nets_box_iou_by_variant": summarise([dict(r, iou=r["box_iou"]) for r in net_rows], "variant"),
        "nets_median_mask_vs_gt_area": {
            v: round(statistics.median(r["mask_area_frac"] / max(r["gt_area_frac"], 1e-9)
                                       for r in net_rows if r["variant"] == v), 2)
            for v in ("1-click", "3-click")
        },
        "seconds_per_image_median": {
            "boxes": round(statistics.median(box_t), 3) if box_t else None,
            "nets": round(statistics.median(net_t), 3) if net_t else None,
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    stem = Path(args.model).stem
    (OUT / f"{stem}_report.json").write_text(json.dumps(report, indent=2))
    (OUT / f"{stem}_rows.json").write_text(json.dumps({"boxes": box_rows, "nets": net_rows}))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
