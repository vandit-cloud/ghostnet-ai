"""A job that stops early must not leave its survey reading PROCESSING.

Found 11 Dec 2026 reading processing_service: the cancel path and the crash
handler both finished the JOB but never touched the SURVEY, and the crash
handler sent no `job.updated`, so the processing page waited forever.
"""

import uuid

import pytest

from app.models.enums import JobStatus, SurveyStatus
from app.models.processing_job import ProcessingJob
from app.models.sonar_frame import SonarFrame
from app.models.survey import Survey
from app.models.survey_file import SurveyFile
from app.services import processing_service


@pytest.fixture()
def events(monkeypatch):
    sent = []

    async def fake_emit(survey_id, event, payload):
        sent.append((event, payload))

    monkeypatch.setattr(processing_service, "_emit", fake_emit)
    return sent


@pytest.fixture()
def queued_job(db_session):
    survey = Survey(name="terminal-" + uuid.uuid4().hex[:6])
    db_session.add(survey)
    db_session.flush()
    sf = SurveyFile(
        survey_id=survey.id, filename="f.png", storage_reference="x/f.png",
        format="png", size=1, checksum="c",
    )
    db_session.add(sf)
    db_session.flush()
    db_session.add(SonarFrame(survey_id=survey.id, file_id=sf.id, frame_id="f0", image_reference="f0.png"))
    job = ProcessingJob(survey_id=survey.id, status=JobStatus.QUEUED, frames_total=1)
    db_session.add(job)
    db_session.commit()
    return survey.id, job.id


def _reload(db_session, survey_id, job_id):
    db_session.expire_all()
    return db_session.get(Survey, survey_id), db_session.get(ProcessingJob, job_id)


async def test_cancel_before_any_frame_returns_survey_to_uploaded(db_session, queued_job, events, monkeypatch):
    survey_id, job_id = queued_job
    monkeypatch.setattr(processing_service, "get_ai_adapter", lambda: object())
    processing_service._cancel_flags.add(str(job_id))

    await processing_service._run_job(job_id)

    survey, job = _reload(db_session, survey_id, job_id)
    assert job.status == JobStatus.CANCELLED
    assert survey.status == SurveyStatus.UPLOADED


async def test_a_crash_marks_the_survey_failed_and_tells_the_page(db_session, queued_job, events, monkeypatch):
    survey_id, job_id = queued_job

    def boom():
        raise RuntimeError("adapter exploded")

    monkeypatch.setattr(processing_service, "get_ai_adapter", boom)

    await processing_service._run_job(job_id)

    survey, job = _reload(db_session, survey_id, job_id)
    assert job.status == JobStatus.FAILED
    assert survey.status == SurveyStatus.FAILED
    assert events[-1][0] == "job.updated"
    assert events[-1][1]["status"] == JobStatus.FAILED
