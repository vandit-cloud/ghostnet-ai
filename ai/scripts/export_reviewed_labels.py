"""Export reviewed labels from the app into a training batch (reviewed-learning, step 3a).

    E:/ghostnet-docker-demo/app/backend/.venv/Scripts/python.exe ai/scripts/export_reviewed_labels.py --dry-run
    E:/ghostnet-docker-demo/app/backend/.venv/Scripts/python.exe ai/scripts/export_reviewed_labels.py

Reads the labelling tables (beta DB by default) and writes one dated BATCH:

    E:/New folder/ai/data/reviewed_batches/<UTC stamp>/
        train/images/REVIEWED__<survey8>__<frame>.png
        train/labels/REVIEWED__<survey8>__<frame>.txt   YOLO det, classes 0-3
        train/masks/REVIEWED__<survey8>__<frame>.png    ghost_net pixel mask (0/255), when painted
        manifest.jsonl                                  one row per frame: who, how, which session
        report.json                                     counts, and every frame held back and why

Why a batch folder and not data/interim/REVIEWED
-----------------------------------------------
build_dataset.py splits any source without a SPLIT_POLICY entry RANDOMLY, and
its own comments record what that does: adding a source to the random pool
reshuffles every other member of it and moves the frozen test split. A batch
therefore lands outside interim/. Merging it is a separate, deliberate step
that first adds  "REVIEWED": {"mode": "fixed", "map": {"train": "train"}}.

What is held back, and why (each one is counted in report.json)
---------------------------------------------------------------
* A frame whose image bytes are in the VAL or TEST split. Refused outright --
  checked by content hash, so a renamed copy is still caught. Labelling a test
  frame through a tool and training on it is exactly the leak the frozen split
  exists to prevent.
* A frame already in TRAIN (same hash). Its labels are a measurement against
  the expert labels (the timing trial), not new data. --include-train-duplicates
  exports them anyway, for a label-correction review.
* Surveys whose name says BROKEN (trial B ran with the wreck click failing).
* A ghost_net mask that is the U-Net outline accepted UNTOUCHED (source "unet").
  Training a model on its own unchecked output teaches it nothing and can
  entrench its mistakes -- trial C accepted 7 U-Net nets on a pot frame.
  --include-unedited-model overrides, deliberately.

Only the NEWEST session per frame counts: a re-save is a correction.
ghost_net goes out as a pixel mask only, never as detector boxes -- nets are
served by the U-Net, and a box around a dotted chain is mostly seabed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import psycopg

DATA = Path("E:/New folder/ai/data")
PROCESSED = DATA / "processed"
OUT_ROOT = DATA / "reviewed_batches"
UPLOADS = Path("E:/ghostnet-docker-demo/app/backend/uploads")
DSN = "postgresql://ghostnet:ghostnet@localhost:5432/ghostnet_beta"
CLASS_IDS = {"wreck": 0, "plane": 1, "debris": 2, "ghost_pot": 3}  # ghost_net (4) goes out as a mask
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def split_hashes() -> dict[str, str]:
    """{sha256: split} over processed/{train,val,test}/images, cached by size+mtime."""
    cache_path = OUT_ROOT / "_split_hashes.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    out, fresh = {}, {}
    for split in ("train", "val", "test"):
        for p in (PROCESSED / split / "images").iterdir():
            if p.suffix.lower() not in IMAGE_EXTS:
                continue
            st = p.stat()
            key = f"{split}/{p.name}"
            hit = cache.get(key)
            digest = hit[2] if hit and hit[0] == st.st_size and hit[1] == st.st_mtime else sha256(p)
            fresh[key] = [st.st_size, st.st_mtime, digest]
            # val/test win over train if the same bytes are in two splits.
            if out.get(digest) not in ("val", "test"):
                out[digest] = split
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(fresh), encoding="utf-8")
    return out


def yolo_line(cls_id: int, box: list[float], w: int, h: int) -> str:
    x1, y1, x2, y2 = (max(0.0, min(v, lim)) for v, lim in zip(box, (w, h, w, h)))
    return f"{cls_id} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}"


def decide(frame: dict, split_of: dict[str, str], args) -> str | None:
    """Why this frame is held back, or None to export it."""
    if "BROKEN" in (frame["survey_name"] or "").upper():
        return "broken_survey"
    split = split_of.get(frame["sha"])
    if split in ("val", "test"):
        return f"in_{split}_split"
    if split == "train" and not args.include_train_duplicates:
        return "already_in_train"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=DSN)
    ap.add_argument("--out", default=None, help="batch dir (default: reviewed_batches/<UTC stamp>)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--include-train-duplicates", action="store_true")
    ap.add_argument("--include-unedited-model", action="store_true")
    args = ap.parse_args()

    import cv2

    with psycopg.connect(args.dsn) as conn:
        latest = conn.execute(
            """select distinct on (ls.frame_id)
                      ls.id::text, ls.frame_id::text, f.frame_id, f.image_reference, s.id::text, s.name,
                      ls.labeller, ls.mode, ls.created_at, ls.net_mask_reference
               from labelling_sessions ls
               join sonar_frames f on f.id = ls.frame_id
               join surveys s on s.id = f.survey_id
               order by ls.frame_id, ls.created_at desc""").fetchall()
        labels: dict[str, list] = {}
        for sid, cls, x1, y1, x2, y2, src in conn.execute(
                "select session_id::text, label_class, x1, y1, x2, y2, source from frame_labels").fetchall():
            labels.setdefault(sid, []).append((cls, [x1, y1, x2, y2], src))

    split_of = split_hashes()
    held, rows, written = Counter(), [], Counter()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else OUT_ROOT / stamp

    for sid, fid, frame_name, image_ref, survey_id, survey_name, labeller, mode, created, mask_ref in latest:
        img_path = Path(image_ref)
        img_path = img_path if img_path.is_absolute() else UPLOADS / image_ref
        if not img_path.exists():
            held["image_missing"] += 1
            continue
        frame = {"sha": sha256(img_path), "survey_name": survey_name}
        reason = decide(frame, split_of, args)
        if reason:
            held[reason] += 1
            continue

        mine = labels.get(sid, [])
        sources = Counter(src for _, _, src in mine)
        net_from_model_only = mask_ref is not None and sources.get("unet", 0) > 0 and sources.get("brush", 0) == 0
        use_mask = mask_ref is not None and (not net_from_model_only or args.include_unedited_model)
        if net_from_model_only and not args.include_unedited_model:
            held["net_mask_unedited_model"] += 1  # the boxes still go out; only the mask is held

        img = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
        h, w = img.shape
        stem = f"REVIEWED__{survey_id[:8]}__{frame_name}"
        lines = [yolo_line(CLASS_IDS[c], b, w, h) for c, b, _ in mine if c in CLASS_IDS]
        rows.append({
            "stem": stem, "frame_id": fid, "survey": survey_name, "session_id": sid, "labeller": labeller,
            "mode": mode, "saved_at": created.isoformat(), "sha256": frame["sha"], "n_boxes": len(lines),
            "net_mask": bool(use_mask), "sources": dict(sources), "negative": not lines and not use_mask,
        })
        if args.dry_run:
            continue
        for sub in ("images", "labels", "masks"):
            (out / "train" / sub).mkdir(parents=True, exist_ok=True)
        shutil.copy2(img_path, out / "train" / "images" / f"{stem}{img_path.suffix.lower()}")
        (out / "train" / "labels" / f"{stem}.txt").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        if use_mask:
            mask = cv2.imread(str(UPLOADS / mask_ref), cv2.IMREAD_GRAYSCALE)
            cv2.imwrite(str(out / "train" / "masks" / f"{stem}.png"), (mask > 0).astype("uint8") * 255)
            written["masks"] += 1
        written["frames"] += 1
        written["boxes"] += len(lines)

    report = {
        "created_utc": stamp, "dsn_db": args.dsn.rsplit("/", 1)[-1], "dry_run": args.dry_run,
        "frames_considered": len(latest), "exported": len(rows), "held_back": dict(held),
        "negatives": sum(r["negative"] for r in rows),
        "options": {"include_train_duplicates": args.include_train_duplicates,
                    "include_unedited_model": args.include_unedited_model},
        "merge_note": 'Before merging into data/interim, add "REVIEWED": {"mode": "fixed", "map": {"train": "train"}} '
                      "to SPLIT_POLICY in build_dataset.py, or the random split will move the test split.",
    }
    if not args.dry_run and rows:
        (out / "manifest.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        report.update(written)
        (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(json.dumps(report, indent=2))
    if rows and not args.dry_run:
        print(f"batch written: {out}")
    elif not rows:
        print("nothing to export (see held_back)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
