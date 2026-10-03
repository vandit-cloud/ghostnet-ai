"""Labelling screen API. Models are never loaded: SAM and the image decode are
monkeypatched, so these test the routing and the record, not the networks."""

from datetime import datetime, timedelta, timezone

import pytest

from app.models.sonar_frame import SonarFrame
from app.models.survey import Survey
from app.models.survey_file import SurveyFile
from app.services import labelling_service as svc


@pytest.fixture()
def frame(db_session):
    survey = Survey(name="Labelling survey")
    db_session.add(survey)
    db_session.flush()
    sf = SurveyFile(
        survey_id=survey.id, filename="f.png", storage_reference=f"{survey.id}/f.png", format="png",
        size=10, checksum="x", validation_status="VALID", metadata_status="VALID",
    )
    db_session.add(sf)
    db_session.flush()
    fr = SonarFrame(survey_id=survey.id, file_id=sf.id, frame_id="F-001", image_reference=sf.storage_reference)
    db_session.add(fr)
    db_session.commit()
    return fr


@pytest.fixture()
def frame_1000x500(monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _path: (1000, 500))


def _save(client, headers, frame_id, *, mode="tool", labels=None, seconds=30):
    start = datetime(2026, 10, 4, 10, 0, tzinfo=timezone.utc)
    return client.put(
        f"/api/v1/labelling/frames/{frame_id}/labels",
        headers=headers,
        json={
            "mode": mode,
            "started_at": start.isoformat(),
            "finished_at": (start + timedelta(seconds=seconds)).isoformat(),
            "prelabels_shown": 2,
            "labels": labels if labels is not None else [
                {"label_class": "wreck", "box": [10, 20, 110, 220], "source": "sam", "model_score": 0.81},
            ],
        },
    )


def test_config_carries_the_measured_routes(client, auth_headers):
    body = client.get("/api/v1/labelling/config", headers=auth_headers).json()
    assert body["routes"]["wreck"] == "sam"
    assert body["routes"]["ghost_pot"] == "stamp"
    assert body["routes"]["debris"] == "drag"
    assert body["routes"]["ghost_net"] == "unet"
    assert set(body["stamps"]) >= {"ghost_pot", "wreck"}


def test_pot_click_drops_a_train_median_stamp(client, auth_headers, frame, frame_1000x500):
    r = client.post(f"/api/v1/labelling/frames/{frame.id}/click", headers=auth_headers,
                    json={"label_class": "ghost_pot", "x": 500, "y": 250})
    assert r.status_code == 200, r.text
    body = r.json()
    s = svc.stamp_sizes()["ghost_pot"]
    x1, y1, x2, y2 = body["box"]
    assert (body["route"], body["source"], body["autofill"]) == ("stamp", "stamp", True)
    assert x2 - x1 == pytest.approx(s["w_frac"] * 1000)
    assert y2 - y1 == pytest.approx(s["h_frac"] * 500)
    assert ((x1 + x2) / 2, (y1 + y2) / 2) == pytest.approx((500, 250))


def test_stamp_is_clipped_to_the_frame(client, auth_headers, frame, frame_1000x500):
    body = client.post(f"/api/v1/labelling/frames/{frame.id}/click", headers=auth_headers,
                       json={"label_class": "ghost_pot", "x": 2, "y": 2}).json()
    assert body["box"][0] == 0 and body["box"][1] == 0


def test_debris_has_no_click_tool(client, auth_headers, frame):
    r = client.post(f"/api/v1/labelling/frames/{frame.id}/click", headers=auth_headers,
                    json={"label_class": "debris", "x": 5, "y": 5})
    assert r.status_code == 422
    assert "NO_CLICK_TOOL" in r.text


def test_temporary_autofill_rule():
    assert svc.sam_autofill(0.7, 0.01) is True
    assert svc.sam_autofill(0.69, 0.01) is False
    assert svc.sam_autofill(0.95, 0.6) is False


def test_wreck_click_routes_through_sam_and_the_autofill_rule(client, auth_headers, frame, monkeypatch):
    monkeypatch.setattr(svc, "sam_outline",
                        lambda _p, x, y: {"box": [x - 10, y - 10, x + 10, y + 10], "score": 0.9, "mask_area_frac": 0.01})
    seen = {}

    def rule(score, area):
        seen["args"] = (score, area)
        return True

    monkeypatch.setattr(svc, "sam_autofill", rule)
    body = client.post(f"/api/v1/labelling/frames/{frame.id}/click", headers=auth_headers,
                       json={"label_class": "wreck", "x": 100, "y": 100}).json()
    assert body["source"] == "sam" and body["autofill"] is True
    assert body["box"] == [90, 90, 110, 110]
    assert seen["args"] == (0.9, 0.01)


def test_save_then_read_back_the_newest_session(client, auth_headers, auth_identity, frame):
    assert _save(client, auth_headers, frame.id, seconds=30).status_code == 201
    r = _save(client, auth_headers, frame.id, seconds=12, labels=[
        {"label_class": "ghost_pot", "box": [1, 1, 9, 9], "source": "stamp"},
        {"label_class": "debris", "box": [20, 20, 90, 90], "source": "manual"},
    ])
    assert r.status_code == 201, r.text
    latest = client.get(f"/api/v1/labelling/frames/{frame.id}/labels", headers=auth_headers).json()
    assert latest["seconds"] == 12
    assert latest["labeller"] == auth_identity["username"]
    assert sorted(lab["label_class"] for lab in latest["labels"]) == ["debris", "ghost_pot"]

    frames = client.get("/api/v1/labelling/frames", headers=auth_headers,
                        params={"survey_id": str(frame.survey_id)}).json()
    assert frames[0]["n_sessions"] == 2 and frames[0]["n_labels"] == 2


def test_hand_mode_refuses_tool_made_labels(client, auth_headers, frame):
    r = _save(client, auth_headers, frame.id, mode="hand")  # default label is source=sam
    assert r.status_code == 422
    assert "TOOL_IN_HAND_MODE" in r.text


def test_contract_class_is_not_a_training_label(client, auth_headers, frame):
    r = _save(client, auth_headers, frame.id, labels=[
        {"label_class": "natural", "box": [1, 1, 9, 9], "source": "manual"},
    ])
    assert r.status_code == 422


def test_detector_class_reads_the_finer_class_from_notes():
    det = {"class": "debris", "evidence_summary": {"notes": "detector class: wreck"}}
    assert svc.detector_class(det) == "wreck"
    assert svc.detector_class({"class": "ghost_net", "evidence_summary": {"notes": None}}) == "ghost_net"


# --------------------------------------------------------------------------- #
# Net brush: a painted mask is the label, polygons are derived from it
# --------------------------------------------------------------------------- #

def _mask_png_b64(w: int, h: int, blobs: list[tuple[int, int, int, int]], rgba: bool = True) -> str:
    import base64

    import cv2
    import numpy as np

    img = np.zeros((h, w, 4) if rgba else (h, w), np.uint8)
    for x1, y1, x2, y2 in blobs:
        if rgba:
            img[y1:y2, x1:x2] = (240, 94, 120, 255)  # net colour, opaque
        else:
            img[y1:y2, x1:x2] = 255
    ok, buf = cv2.imencode(".png", img)
    return base64.b64encode(buf.tobytes()).decode()


@pytest.fixture()
def tmp_storage(tmp_path):
    from app.main import app
    from app.storage.local import LocalStorageBackend, get_storage_backend

    store = LocalStorageBackend(str(tmp_path))
    app.dependency_overrides[get_storage_backend] = lambda: store
    yield store
    app.dependency_overrides.pop(get_storage_backend, None)


def _save_mask(client, headers, frame_id, b64, *, mode="tool", source="brush", labels=None):
    start = datetime(2026, 10, 4, 10, 0, tzinfo=timezone.utc)
    return client.put(
        f"/api/v1/labelling/frames/{frame_id}/labels", headers=headers,
        json={"mode": mode, "started_at": start.isoformat(),
              "finished_at": (start + timedelta(seconds=40)).isoformat(),
              "labels": labels or [], "net_mask_png": b64, "net_mask_source": source},
    )


def test_painted_mask_becomes_one_net_label_per_blob(client, auth_headers, frame, tmp_storage, monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _p: (200, 100))
    b64 = _mask_png_b64(200, 100, [(10, 10, 60, 14), (100, 50, 104, 90)])
    r = _save_mask(client, auth_headers, frame.id, b64, labels=[
        {"label_class": "wreck", "box": [120, 5, 190, 40], "source": "manual"},
    ])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_net_mask"] is True
    nets = sorted((lab for lab in body["labels"] if lab["label_class"] == "ghost_net"), key=lambda lab: lab["box"][0])
    assert [lab["box"] for lab in nets] == [[10, 10, 60, 14], [100, 50, 104, 90]]
    assert all(lab["source"] == "brush" and lab["polygon"] for lab in nets)
    assert any(lab["label_class"] == "wreck" for lab in body["labels"])
    stored = list(tmp_storage.root.rglob("*_netmask_*.png"))
    assert len(stored) == 1


def test_mask_painted_box_replaces_dragged_net_boxes(client, auth_headers, frame, tmp_storage, monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _p: (200, 100))
    r = _save_mask(client, auth_headers, frame.id, _mask_png_b64(200, 100, [(10, 10, 30, 30)], rgba=False),
                   labels=[{"label_class": "ghost_net", "box": [0, 0, 199, 99], "source": "manual"}])
    nets = [lab for lab in r.json()["labels"] if lab["label_class"] == "ghost_net"]
    assert [lab["box"] for lab in nets] == [[10, 10, 30, 30]]


def test_mask_of_the_wrong_size_is_refused(client, auth_headers, frame, tmp_storage, monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _p: (200, 100))
    r = _save_mask(client, auth_headers, frame.id, _mask_png_b64(100, 100, [(10, 10, 30, 30)]))
    assert r.status_code == 422 and "NET_MASK_SIZE" in r.text


def test_hand_mode_may_paint_but_not_accept_the_unet_outline(client, auth_headers, frame, tmp_storage, monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _p: (200, 100))
    b64 = _mask_png_b64(200, 100, [(10, 10, 30, 30)])
    assert _save_mask(client, auth_headers, frame.id, b64, mode="hand", source="brush").status_code == 201
    r = _save_mask(client, auth_headers, frame.id, b64, mode="hand", source="unet")
    assert r.status_code == 422 and "TOOL_IN_HAND_MODE" in r.text


def test_stray_brush_ticks_are_not_labels(client, auth_headers, frame, tmp_storage, monkeypatch):
    monkeypatch.setattr(svc, "image_size", lambda _p: (200, 100))
    r = _save_mask(client, auth_headers, frame.id, _mask_png_b64(200, 100, [(5, 5, 6, 6)]))
    assert r.status_code == 201
    assert r.json()["labels"] == [] and r.json()["has_net_mask"] is False
