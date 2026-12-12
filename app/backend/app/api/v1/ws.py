import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core import db as db_module
from app.core.security import decode_access_token
from app.models.survey import Survey
from app.models.user import User
from app.realtime.manager import manager

router = APIRouter(tags=["realtime"])


def _may_watch(token: str | None, survey_id: str) -> int | None:
    """None if the socket may subscribe, else the close code to use.

    The same rule the REST routes apply through get_current_user, which the
    socket used to skip: a signature-valid token was enough, so a deactivated
    or deleted account kept receiving a survey's events, and any string at all
    was accepted as a survey id. Surveys are not scoped per user in REST
    either, so an active account may watch any survey that exists.
    """
    username = decode_access_token(token) if token else None
    if not username:
        return 4401
    try:
        sid = uuid.UUID(survey_id)
    except ValueError:
        return 4404
    db = db_module.SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        if not user or not user.is_active:
            return 4401
        if db.get(Survey, sid) is None:
            return 4404
        return None
    finally:
        db.close()


@router.websocket("/ws/surveys/{survey_id}")
async def survey_events(websocket: WebSocket, survey_id: str) -> None:
    refusal = _may_watch(websocket.query_params.get("token"), survey_id)
    if refusal is not None:
        await websocket.close(code=refusal)
        return

    await manager.connect(survey_id, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await manager.disconnect(survey_id, websocket)
