"""Labelling screen API (beta, reviewed-learning branch).

Training labels live apart from detections and reviews: a detection is what
the model said, a review is a human verdict on it, and a label is the ground
truth a model is trained on. Folding them into one table is how a model ends
up graded on its own homework.
"""

import base64
import binascii
import uuid

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user, require_roles
from app.core.errors import ApiError
from app.models.enums import Role
from app.models.frame_label import LabellingSession
from app.models.sonar_frame import SonarFrame
from app.models.user import User
from app.schemas.labelling import (
    ClickIn,
    ClickOut,
    LabelOut,
    LabellingConfigOut,
    LabellingFrameOut,
    LabellingSessionOut,
    PrelabelOut,
    SaveLabelsIn,
)
from app.services import audit_service
from app.services import labelling_service as svc
from app.storage.local import StorageBackend, get_storage_backend

router = APIRouter(prefix="/labelling", tags=["labelling"], dependencies=[Depends(get_current_user)])
_writers = require_roles(Role.ADMIN, Role.OPERATOR, Role.REVIEWER)


def _session_out(s: LabellingSession) -> LabellingSessionOut:
    return LabellingSessionOut(
        id=s.id,
        frame_id=s.frame_id,
        labeller=s.labeller,
        mode=s.mode,
        started_at=s.started_at,
        finished_at=s.finished_at,
        seconds=round((s.finished_at - s.started_at).total_seconds(), 1),
        prelabels_shown=s.prelabels_shown,
        has_net_mask=s.net_mask_reference is not None,
        labels=[
            LabelOut(id=lab.id, label_class=lab.label_class, box=[lab.x1, lab.y1, lab.x2, lab.y2],
                     polygon=lab.polygon, source=lab.source, model_score=lab.model_score)
            for lab in s.labels
        ],
    )


@router.get("/config", response_model=LabellingConfigOut)
def get_config() -> LabellingConfigOut:
    return LabellingConfigOut(classes=list(svc.TRAINING_CLASSES), routes=svc.ROUTES, stamps=svc.stamp_sizes())


@router.get("/frames", response_model=list[LabellingFrameOut])
def list_frames(survey_id: uuid.UUID = Query(...), db: Session = Depends(get_db)) -> list[LabellingFrameOut]:
    frames = db.query(SonarFrame).filter(SonarFrame.survey_id == survey_id).order_by(SonarFrame.frame_id).all()
    if not frames:
        return []
    stats = {
        fid: (n, last)
        for fid, n, last in db.query(
            LabellingSession.frame_id, func.count(LabellingSession.id), func.max(LabellingSession.created_at)
        )
        .filter(LabellingSession.frame_id.in_([f.id for f in frames]))
        .group_by(LabellingSession.frame_id)
        .all()
    }
    out = []
    for f in frames:
        n, last = stats.get(f.id, (0, None))
        latest = svc.latest_session(db, f.id) if n else None
        out.append(LabellingFrameOut(id=f.id, frame_id=f.frame_id, survey_id=f.survey_id, n_sessions=n,
                                     n_labels=len(latest.labels) if latest else None, last_labelled_at=last))
    return out


@router.get("/frames/{frame_id}/prelabels", response_model=list[PrelabelOut])
async def get_prelabels(
    frame_id: uuid.UUID,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> list[PrelabelOut]:
    frame = svc.frame_or_404(db, frame_id)
    items = await run_in_threadpool(svc.prelabels, storage.path_for(frame.image_reference))
    return [PrelabelOut(**i) for i in items]


@router.post("/frames/{frame_id}/click", response_model=ClickOut)
async def click(
    frame_id: uuid.UUID,
    payload: ClickIn,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
    _user: User = Depends(_writers),
) -> ClickOut:
    frame = svc.frame_or_404(db, frame_id)
    out = await run_in_threadpool(
        svc.click, storage.path_for(frame.image_reference), payload.label_class, payload.x, payload.y
    )
    return ClickOut(**out)


@router.get("/frames/{frame_id}/labels", response_model=LabellingSessionOut | None)
def get_labels(frame_id: uuid.UUID, db: Session = Depends(get_db)) -> LabellingSessionOut | None:
    svc.frame_or_404(db, frame_id)
    latest = svc.latest_session(db, frame_id)
    return _session_out(latest) if latest else None


@router.put("/frames/{frame_id}/labels", response_model=LabellingSessionOut, status_code=201)
def save_labels(
    request: Request,
    frame_id: uuid.UUID,
    payload: SaveLabelsIn,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
    user: User = Depends(_writers),
) -> LabellingSessionOut:
    svc.frame_or_404(db, frame_id)
    net_mask = None
    if payload.net_mask_png:
        b64 = payload.net_mask_png.split(",", 1)[-1]  # tolerate a data: URL prefix
        try:
            net_mask = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(422, "BAD_NET_MASK", "net_mask_png is not valid base64.")
    # The labeller is the token's user, never a client field -- same rule as
    # detection reviews: a label must not be attributable to someone else.
    session = svc.save_labels(
        db, frame_id, user.username, payload.mode, payload.started_at, payload.finished_at,
        payload.prelabels_shown, [lab.model_dump() for lab in payload.labels],
        net_mask_png=net_mask, net_mask_source=payload.net_mask_source, storage=storage,
    )
    audit_service.log(
        db, actor=user, action="frame.labelled", entity_type="sonar_frame", entity_id=str(frame_id),
        detail={"mode": payload.mode, "n_labels": len(session.labels),
                "net_mask": session.net_mask_reference is not None}, request=request,
    )
    return _session_out(session)


@router.get("/trial", response_model=list[LabellingSessionOut])
def trial_sessions(survey_id: uuid.UUID = Query(...), db: Session = Depends(get_db)) -> list[LabellingSessionOut]:
    """Every session in a survey, for the hand-vs-tool timing comparison."""
    sessions = (
        db.query(LabellingSession)
        .join(SonarFrame, SonarFrame.id == LabellingSession.frame_id)
        .filter(SonarFrame.survey_id == survey_id)
        .order_by(LabellingSession.created_at)
        .all()
    )
    return [_session_out(s) for s in sessions]
