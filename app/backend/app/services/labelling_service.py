"""Labelling screen: pre-labels, click-to-box, and saving training labels.

The tool routing below is MEASURED, not assumed -- see
ai/experiments/sam-click-probe/notes.md (3 Oct 2026, frozen test split,
simulated centre clicks, usable = IoU >= 0.5):

    wreck      SAM2.1-t 0.556   stamp 0.170   -> click runs SAM
    ghost_pot  SAM 0.229        stamp 0.531   -> click drops a stamp box
    debris     SAM 0.186        (median box is 36% of frame) -> drag by hand
    ghost_net  SAM <= 0.06                     -> U-Net pre-draw, then correct
    plane      not probed                      -> drag by hand until it is

Models load lazily and once. A labelling request must never be the thing that
pulls a second copy of a model onto the 4 GB card, so SAM is cached at module
level behind a lock, as ghostnet's own loaders are.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.models.frame_label import FrameLabel, LabellingSession
from app.models.sonar_frame import SonarFrame

REPO_ROOT = Path(__file__).resolve().parents[4]
STAMPS_PATH = REPO_ROOT / "ai" / "configs" / "label_stamps.json"
SAM_WEIGHTS = REPO_ROOT / "ai" / "experiments" / "sam-click-probe" / "weights" / "sam2.1_t.pt"

TRAINING_CLASSES = ("wreck", "plane", "debris", "ghost_pot", "ghost_net")
ROUTES: dict[str, str] = {
    "wreck": "sam",
    "ghost_pot": "stamp",
    "debris": "drag",
    "plane": "drag",
    "ghost_net": "unet",
}
SOURCES = ("prelabel", "sam", "stamp", "manual", "unet", "brush")
MODES = ("hand", "tool")
#: What a hand-mode save may contain: boxes dragged and nets painted by hand.
HAND_SOURCES = ("manual", "brush")
#: Painted net blobs smaller than this many pixels are stray brush ticks.
MIN_NET_BLOB_PX = 6

_SAM = None
_SAM_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# The routing decision for a SAM outline
# --------------------------------------------------------------------------- #

def sam_autofill(score: float, mask_area_frac: float) -> bool:
    """Should a SAM outline be accepted as a label straight away?

    True  -> the box is added to the frame as a finished label (one click done).
    False -> the box is shown as a dashed SUGGESTION the labeller must adjust
             or confirm (an extra action, but never a silently bad label).

    Measured on the frozen TEST split, 836 wrecks, SAM2.1-t, centre clicks
    (so treat as optimistic, and note a cut picked from it is test-tuned):

        score >= 0.5   auto-fills 69% of clicks, 70% of those usable (IoU>=.5)
        score >= 0.7   auto-fills 49%,           74% usable, 51% IoU>=.7
        score >= 0.8   auto-fills 27%,           79% usable, 60% IoU>=.7
        score >= 0.85  auto-fills 15%,           79% usable, 67% IoU>=.7
        below any cut, usable drops to 0.24-0.55

    Whole-frame masks (area > 0.5 of the frame) happen on 3.2% of wreck clicks
    and are usable only 11% of the time.

    Args:
        score: SAM's own confidence for the mask, 0-1.
        mask_area_frac: mask pixels / frame pixels, 0-1.
    """
    # TEMPORARY rule (4 Oct 2026, agreed so trial C can run) -- Vandit to
    # replace. score >= 0.7 auto-fills ~49% of wreck clicks at ~74% usable;
    # the area guard drops the whole-frame masks that are usable only 11% of
    # the time. Trade-off: a low cut saves more clicks but lets more loose
    # boxes into the teaching pile unreviewed; a high cut makes most wreck
    # clicks need a second action.
    return score >= 0.7 and mask_area_frac < 0.5


# --------------------------------------------------------------------------- #
# Click tools
# --------------------------------------------------------------------------- #

@lru_cache
def stamp_sizes() -> dict[str, dict[str, float]]:
    """Per-class median box size as a frame fraction, fitted on TRAIN by
    ai/scripts/fit_label_stamps.py. Never the test split's own median."""
    if not STAMPS_PATH.exists():
        raise ApiError(503, "STAMPS_MISSING", "Run ai/scripts/fit_label_stamps.py first.")
    return json.loads(STAMPS_PATH.read_text(encoding="utf-8"))["stamps"]


def clip_box(box: list[float], w: int, h: int) -> list[float]:
    x1, y1, x2, y2 = box
    return [max(0.0, x1), max(0.0, y1), min(float(w), x2), min(float(h), y2)]


def stamp_box(label_class: str, x: float, y: float, w: int, h: int) -> list[float]:
    s = stamp_sizes()[label_class]
    bw, bh = s["w_frac"] * w, s["h_frac"] * h
    return clip_box([x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2], w, h)


def _load_sam():
    global _SAM
    if _SAM is not None:
        return _SAM
    with _SAM_LOCK:
        if _SAM is None:
            if not SAM_WEIGHTS.exists():
                raise ApiError(503, "SAM_MISSING", f"No SAM weights at {SAM_WEIGHTS.name}.")
            from ultralytics import SAM

            _SAM = SAM(str(SAM_WEIGHTS))
    return _SAM


def sam_outline(image_path: Path, x: float, y: float) -> dict[str, Any]:
    """One positive point -> SAM's mask, as a box plus its score and size."""
    import cv2
    import numpy as np

    img = cv2.imread(str(image_path))
    if img is None:
        raise ApiError(422, "FRAME_UNREADABLE", "The frame image could not be decoded.")
    h, w = img.shape[:2]
    model = _load_sam()
    with _SAM_LOCK:
        res = model(img, points=[[x, y]], labels=[1], verbose=False)[0]
    if res.masks is None or len(res.masks.data) == 0:
        return {"box": None, "score": 0.0, "mask_area_frac": 0.0}
    mask = res.masks.data[0].cpu().numpy().astype(np.uint8)
    if mask.shape != (h, w):
        mask = cv2.resize(mask, (w, h), interpolation=cv2.INTER_NEAREST)
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return {"box": None, "score": 0.0, "mask_area_frac": 0.0}
    score = float(res.boxes.conf[0]) if res.boxes is not None and len(res.boxes.conf) else 0.0
    return {
        "box": [float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1)],
        "score": score,
        "mask_area_frac": float(mask.mean()),
    }


def image_size(image_path: Path) -> tuple[int, int]:
    import cv2

    img = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ApiError(422, "FRAME_UNREADABLE", "The frame image could not be decoded.")
    return img.shape[1], img.shape[0]


def click(image_path: Path, label_class: str, x: float, y: float) -> dict[str, Any]:
    """Turn one click into a box, by the class's measured route."""
    if label_class not in ROUTES:
        raise ApiError(422, "UNKNOWN_CLASS", f"Unknown training class {label_class!r}.")
    route = ROUTES[label_class]
    if route == "stamp":
        w, h = image_size(image_path)
        return {"route": route, "box": stamp_box(label_class, x, y, w, h), "source": "stamp",
                "autofill": True, "score": None}
    if route == "sam":
        out = sam_outline(image_path, x, y)
        if out["box"] is None:
            return {"route": route, "box": None, "source": "sam", "autofill": False, "score": 0.0}
        try:
            autofill = bool(sam_autofill(out["score"], out["mask_area_frac"]))
        except NotImplementedError:
            raise ApiError(501, "AUTOFILL_RULE_MISSING",
                           "Wreck clicks need sam_autofill() in labelling_service.py -- drag a box meanwhile.")
        return {"route": route, "box": out["box"], "source": "sam", "score": round(out["score"], 4),
                "autofill": autofill}
    raise ApiError(422, "NO_CLICK_TOOL", f"{label_class} is labelled by {route}, not by a click.")


# --------------------------------------------------------------------------- #
# Pre-labels
# --------------------------------------------------------------------------- #

def detector_class(det: dict[str, Any]) -> str:
    """The training class behind a contract detection. The contract folds
    wreck, plane and ghost_pot into `debris`; infer.py keeps the finer class
    only in evidence_summary.notes ("detector class: wreck")."""
    notes = (det.get("evidence_summary") or {}).get("notes") or ""
    marker = "detector class: "
    if marker in notes:
        return notes.split(marker, 1)[1].split("|")[0].strip()
    return det["class"]


def prelabels(image_path: Path) -> list[dict[str, Any]]:
    """What the shipped model says about this frame, in training classes.

    Runs the same ghostnet.detect() the processing pipeline runs, so a
    pre-label is exactly what a surveyor would have been shown. Items held
    below the review floor are included but flagged, so a missed-but-close
    object is one accept away rather than a fresh drawing.
    """
    import ghostnet
    from ghostnet import SETTINGS

    payload = ghostnet.detect(str(image_path), {"survey_id": "LABELLING", "frame_id": image_path.stem})
    out = []
    for d in payload.get("detections") or []:
        cls = detector_class(d)
        if cls not in TRAINING_CLASSES:
            continue  # `natural` is not a training class
        x, y, bw, bh = d["bbox"]
        floor = SETTINGS.review_floor_net if cls == "ghost_net" else SETTINGS.review_floor_artificial
        out.append({
            "id": d["detection_id"],
            "label_class": cls,
            "box": [float(x), float(y), float(x + bw), float(y + bh)],
            "polygon": d.get("mask"),
            "score": d["calibrated_confidence"],
            "below_floor": d["calibrated_confidence"] < floor,
            "source": "unet" if cls == "ghost_net" and d.get("mask") else "prelabel",
        })
    return out


# --------------------------------------------------------------------------- #
# Saving
# --------------------------------------------------------------------------- #

def frame_or_404(db: Session, frame_id: uuid.UUID) -> SonarFrame:
    frame = db.get(SonarFrame, frame_id)
    if not frame:
        raise ApiError(404, "FRAME_NOT_FOUND", "Sonar frame was not found.")
    return frame


def latest_session(db: Session, frame_id: uuid.UUID) -> LabellingSession | None:
    return (
        db.query(LabellingSession)
        .filter(LabellingSession.frame_id == frame_id)
        .order_by(LabellingSession.created_at.desc(), LabellingSession.finished_at.desc())
        .first()
    )


def net_mask_labels(png_bytes: bytes, frame_wh: tuple[int, int], source: str) -> tuple[Any, list[dict[str, Any]]]:
    """Decode a painted net mask and derive one ghost_net label per blob.

    Returns (binary mask as uint8 0/255, labels). The mask must be exactly the
    frame's size: the brush paints in frame pixels, so any other size means the
    client and server disagree about the image, and a rescaled mask would put
    the net in the wrong place.
    """
    import cv2
    import numpy as np

    raw = cv2.imdecode(np.frombuffer(png_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ApiError(422, "BAD_NET_MASK", "The net mask is not a readable PNG.")
    if raw.ndim == 3 and raw.shape[2] == 4:
        on = raw[:, :, 3] > 0  # painted on a transparent canvas: alpha is the mask
    elif raw.ndim == 3:
        on = raw.max(axis=2) > 0
    else:
        on = raw > 0
    h, w = on.shape
    if (w, h) != tuple(frame_wh):
        raise ApiError(422, "NET_MASK_SIZE", f"Net mask is {w}x{h}, the frame is {frame_wh[0]}x{frame_wh[1]}.")
    mask = on.astype(np.uint8) * 255

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    labels = []
    for c in contours:
        if cv2.contourArea(c) < MIN_NET_BLOB_PX and len(c) < MIN_NET_BLOB_PX:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        poly = cv2.approxPolyDP(c, 1.0, True).reshape(-1, 2)
        labels.append({
            "label_class": "ghost_net",
            "box": [float(x), float(y), float(x + bw), float(y + bh)],
            "polygon": [[int(px), int(py)] for px, py in poly] if len(poly) >= 3 else None,
            "source": source,
        })
    return mask, labels


def save_labels(
    db: Session,
    frame_id: uuid.UUID,
    labeller: str,
    mode: str,
    started_at: datetime,
    finished_at: datetime,
    prelabels_shown: int,
    labels: list[dict[str, Any]],
    net_mask_png: bytes | None = None,
    net_mask_source: str | None = None,
    storage: Any = None,
) -> LabellingSession:
    if mode not in MODES:
        raise ApiError(422, "BAD_MODE", f"mode must be one of {MODES}.")
    if finished_at < started_at:
        raise ApiError(422, "BAD_TIMING", "finished_at is before started_at.")
    sources_used = [lab["source"] for lab in labels] + ([net_mask_source] if net_mask_png else [])
    if mode == "hand" and any(src not in HAND_SOURCES for src in sources_used):
        # A hand-mode frame that used a tool would quietly flatter the tool's
        # side of the trial by making the hand side faster.
        raise ApiError(422, "TOOL_IN_HAND_MODE", "Hand-mode labels must all be drawn manually.")
    for lab in labels:
        if lab["label_class"] not in TRAINING_CLASSES:
            raise ApiError(422, "UNKNOWN_CLASS", f"Unknown training class {lab['label_class']!r}.")
        if lab["source"] not in SOURCES:
            raise ApiError(422, "BAD_SOURCE", f"source must be one of {SOURCES}.")
        x1, y1, x2, y2 = lab["box"]
        if not (x2 > x1 and y2 > y1):
            raise ApiError(422, "EMPTY_BOX", "A box must have positive width and height.")

    session = LabellingSession(
        frame_id=frame_id,
        labeller=labeller,
        mode=mode,
        started_at=started_at,
        finished_at=finished_at,
        prelabels_shown=prelabels_shown,
    )

    if net_mask_png:
        if net_mask_source not in ("brush", "unet"):
            raise ApiError(422, "BAD_SOURCE", "net_mask_source must be 'brush' or 'unet'.")
        import cv2

        frame = frame_or_404(db, frame_id)
        image_path = storage.path_for(frame.image_reference)
        mask, net_labels = net_mask_labels(net_mask_png, image_size(image_path), net_mask_source)
        if net_labels:
            ok, buf = cv2.imencode(".png", mask)  # stored as clean 0/255, not the RGBA paint layer
            import io

            ref, _, _ = storage.save(str(frame.survey_id), f"netmask_{frame.frame_id}.png", io.BytesIO(buf.tobytes()))
            session.net_mask_reference = ref
            labels = [lab for lab in labels if lab["label_class"] != "ghost_net"] + net_labels

    for lab in labels:
        x1, y1, x2, y2 = lab["box"]
        session.labels.append(FrameLabel(
            label_class=lab["label_class"], x1=x1, y1=y1, x2=x2, y2=y2,
            polygon=lab.get("polygon"), source=lab["source"], model_score=lab.get("model_score"),
        ))
    db.add(session)
    db.commit()
    db.refresh(session)
    return session
