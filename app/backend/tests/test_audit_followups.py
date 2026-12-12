"""Fixes for the 11 Dec 2026 audit of main: AI warnings kept, viewers cannot
create reports, admins can issue reset tokens, the socket checks the account
and the survey."""

import uuid

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core import db as db_module
from app.core.security import create_access_token, hash_password
from app.models.enums import Role
from app.models.processing_job import ProcessingJob
from app.models.user import User
from app.schemas.ai_contract import AIInferResponse
from app.services import processing_service
from app.services.processing_service import MAX_WARNING_KINDS, OTHER_WARNINGS_KEY, merge_warnings

from tests.test_job_terminal_states import _reload, events, queued_job  # noqa: F401  (fixtures)


def _user(role: Role = Role.OPERATOR, active: bool = True) -> tuple[str, dict]:
    s = db_module.SessionLocal()
    name = f"{role.value}-{uuid.uuid4().hex[:8]}"
    s.add(User(username=name, password_hash=hash_password("password123"), display_name=name, role=role, is_active=active))
    s.commit()
    s.close()
    return name, {"Authorization": f"Bearer {create_access_token(name)}"}


# --- AI warnings --------------------------------------------------------------


def test_warnings_are_counted_once_per_frame():
    tally = merge_warnings({}, ["no position", "no position", "dropout"])
    tally = merge_warnings(tally, ["no position"])
    assert tally == {"no position": 2, "dropout": 1}


def test_warning_kinds_are_capped():
    tally = merge_warnings({}, [f"w{i}" for i in range(MAX_WARNING_KINDS + 5)])
    assert len(tally) == MAX_WARNING_KINDS + 1
    assert tally[OTHER_WARNINGS_KEY] == 5


async def test_a_run_keeps_and_broadcasts_the_ai_warnings(db_session, queued_job, events, monkeypatch):  # noqa: F811
    survey_id, job_id = queued_job

    class Adapter:
        def analyze_frame(self, **kw):
            return AIInferResponse(survey_id=kw["survey_id"], frame_id=kw["frame_id"], detections=[],
                                   warnings=["no position: survey metadata is missing altitude_m"])

    monkeypatch.setattr(processing_service, "get_ai_adapter", lambda: Adapter())
    await processing_service._run_job(job_id)

    _survey, job = _reload(db_session, survey_id, job_id)
    assert job.ai_warnings == {"no position: survey metadata is missing altitude_m": 1}
    frame_events = [p for e, p in events if e == "frame.processed"]
    assert frame_events[0]["warnings"] == ["no position: survey metadata is missing altitude_m"]


# --- reports RBAC ---------------------------------------------------------------


def test_a_viewer_cannot_create_a_report(client):
    _name, viewer = _user(Role.VIEWER)
    _op, operator = _user(Role.OPERATOR)
    survey = client.post("/api/v1/surveys", json={"name": "rbac"}, headers=operator).json()
    body = {"survey_id": survey["id"], "type": "full_survey", "format": "csv"}

    assert client.post("/api/v1/reports", json=body, headers=viewer).status_code == 403
    assert client.post("/api/v1/reports", json=body, headers=operator).status_code == 202


# --- password reset issuing -------------------------------------------------------


def test_admin_issued_reset_token_works_once(client):
    _admin_name, admin = _user(Role.ADMIN)
    target_name, target = _user(Role.OPERATOR)
    s = db_module.SessionLocal()
    target_id = s.query(User).filter(User.username == target_name).one().id
    s.close()

    # Only an admin may issue one.
    assert client.post(f"/api/v1/users/{target_id}/reset-password", headers=target).status_code == 403

    issued = client.post(f"/api/v1/users/{target_id}/reset-password", headers=admin)
    assert issued.status_code == 201
    token = issued.json()["token"]

    ok = client.post("/api/v1/auth/reset-password", json={"token": token, "new_password": "fresh-pass-1"})
    assert ok.status_code == 204
    again = client.post("/api/v1/auth/reset-password", json={"token": token, "new_password": "fresh-pass-2"})
    assert again.status_code == 400
    login = client.post("/api/v1/auth/login", json={"username": target_name, "password": "fresh-pass-1"})
    assert login.status_code == 200


def test_issuing_a_new_token_spends_the_old_one(client):
    _a, admin = _user(Role.ADMIN)
    target_name, _ = _user(Role.OPERATOR)
    s = db_module.SessionLocal()
    target_id = s.query(User).filter(User.username == target_name).one().id
    s.close()

    first = client.post(f"/api/v1/users/{target_id}/reset-password", headers=admin).json()["token"]
    client.post(f"/api/v1/users/{target_id}/reset-password", headers=admin)
    stale = client.post("/api/v1/auth/reset-password", json={"token": first, "new_password": "whatever-1"})
    assert stale.status_code == 400


def test_reset_for_an_unknown_user_is_404(client):
    _a, admin = _user(Role.ADMIN)
    assert client.post(f"/api/v1/users/{uuid.uuid4()}/reset-password", headers=admin).status_code == 404


# --- websocket access ------------------------------------------------------------


def _ws_close_code(client, survey_id: str, token: str) -> int | None:
    try:
        with client.websocket_connect(f"/api/v1/ws/surveys/{survey_id}?token={token}"):
            return None
    except WebSocketDisconnect as exc:
        return exc.code


def test_socket_refuses_a_deactivated_account(client):
    name, headers = _user(Role.OPERATOR)
    survey = client.post("/api/v1/surveys", json={"name": "ws"}, headers=headers).json()
    token = headers["Authorization"].split()[1]
    s = db_module.SessionLocal()
    s.query(User).filter(User.username == name).update({"is_active": False})
    s.commit()
    s.close()
    assert _ws_close_code(client, survey["id"], token) == 4401


def test_socket_refuses_a_survey_that_does_not_exist(client):
    _name, headers = _user(Role.OPERATOR)
    token = headers["Authorization"].split()[1]
    assert _ws_close_code(client, str(uuid.uuid4()), token) == 4404
    assert _ws_close_code(client, "not-a-uuid", token) == 4404


def test_socket_accepts_an_active_user_on_a_real_survey(client):
    _name, headers = _user(Role.VIEWER)
    _op, operator = _user(Role.OPERATOR)
    survey = client.post("/api/v1/surveys", json={"name": "ws-ok"}, headers=operator).json()
    assert _ws_close_code(client, survey["id"], headers["Authorization"].split()[1]) is None
