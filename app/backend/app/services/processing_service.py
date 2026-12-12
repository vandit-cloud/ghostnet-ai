import asyncio
import logging
import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core import db as db_module
from app.core.errors import ApiError
from app.models.detection import Detection
from app.models.enums import JobStage, JobStatus, SurveyStatus
from app.models.processing_job import ProcessingJob
from app.models.sonar_frame import SonarFrame
from app.models.survey import Survey
from app.realtime.manager import manager
from app.schemas.ai_contract import AIFrameMetadata
from app.services import detection_service
from app.services.ai_service import AIServiceAdapter, get_ai_adapter

logger = logging.getLogger("ghostnet.processing")

_running_tasks: dict[str, asyncio.Task] = {}
_cancel_flags: set[str] = set()

#: Inference runs on a worker thread (see `_analyze`), and this keeps it to one
#: frame at a time across all jobs -- which is what running it on the event
#: loop used to guarantee implicitly. The models are shared module-level
#: objects, and two jobs scoring at once would contend for one 4 GB GPU anyway.
_INFERENCE_LOCK = threading.Lock()


def _analyze(adapter: AIServiceAdapter, **kwargs):
    with _INFERENCE_LOCK:
        return adapter.analyze_frame(**kwargs)

#: Distinct warning messages kept per job. Most are identical on every frame
#: ("no position: ..."), but a few carry a number, and a run must not grow an
#: unbounded JSON blob. Past the cap, the rest are counted under one key.
MAX_WARNING_KINDS = 25
OTHER_WARNINGS_KEY = "other warnings"


def merge_warnings(existing: dict | None, frame_warnings: list[str]) -> dict:
    """Fold one frame's warnings into the job's {message: frames} tally.

    Returns a NEW dict: the column is plain JSON, and SQLAlchemy only notices
    a reassignment, not an in-place mutation.
    """
    out = dict(existing or {})
    for message in dict.fromkeys(frame_warnings):     # once per frame, in order
        key = message if message in out or len(out) < MAX_WARNING_KINDS else OTHER_WARNINGS_KEY
        out[key] = out.get(key, 0) + 1
    return out


ACTIVE_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.VALIDATING, JobStatus.PROCESSING)


def get_job_or_404(db: Session, job_id: uuid.UUID) -> ProcessingJob:
    job = db.get(ProcessingJob, job_id)
    if not job:
        raise ApiError(404, "JOB_NOT_FOUND", "Processing job was not found.")
    return job


def count_active_jobs_for_user(db: Session, user_id: uuid.UUID) -> int:
    """How many of this user's surveys currently have a job in an active
    state -- the per-user concurrent-job quota (rate limiting)."""
    return (
        db.query(ProcessingJob)
        .join(Survey, Survey.id == ProcessingJob.survey_id)
        .filter(Survey.created_by_user_id == user_id, ProcessingJob.status.in_(ACTIVE_JOB_STATUSES))
        .count()
    )


def get_active_job_for_survey(db: Session, survey_id: uuid.UUID) -> ProcessingJob | None:
    return (
        db.query(ProcessingJob)
        .filter(ProcessingJob.survey_id == survey_id, ProcessingJob.status.in_(ACTIVE_JOB_STATUSES))
        .order_by(ProcessingJob.created_at.desc())
        .first()
    )


def get_latest_job_for_survey(db: Session, survey_id: uuid.UUID) -> ProcessingJob | None:
    """The survey's most recent job, whatever state it is in.

    `get_active_job_for_survey` deliberately returns nothing once a job leaves
    QUEUED|VALIDATING|PROCESSING, which is right for "is something running?"
    and wrong for "what happened to my run?". The processing page needs the
    second question answered -- it used to derive the job id from the active
    endpoint, so the instant a job completed the id evaporated and the page
    reported that nothing had ever run. This is the one source of truth it
    reads instead.
    """
    return (
        db.query(ProcessingJob)
        .filter(ProcessingJob.survey_id == survey_id)
        .order_by(ProcessingJob.created_at.desc())
        .first()
    )


#: Upper bound on a job-history request. A survey accumulates one job per run,
#: so this is generous in practice; it exists so a caller cannot ask for an
#: unbounded scan of a pathological survey that was re-processed hundreds of
#: times.
MAX_JOB_HISTORY = 50


def list_jobs_for_survey(db: Session, survey_id: uuid.UUID, limit: int = 10) -> list[ProcessingJob]:
    """This survey's runs, newest first.

    `get_latest_job_for_survey` answers "what happened to my run?" for the one
    current run and nothing else, so a re-processed survey had no way to say
    how this run compares with the one before it -- the previous job row exists
    but was unreachable through the API. Ordered by `created_at` descending so
    index 0 is the current run and index 1 is the one it replaced, which is the
    comparison the processing page draws.
    """
    return (
        db.query(ProcessingJob)
        .filter(ProcessingJob.survey_id == survey_id)
        .order_by(ProcessingJob.created_at.desc())
        .limit(min(limit, MAX_JOB_HISTORY))
        .all()
    )


def survey_frames_in_order(db: Session, survey_id: uuid.UUID) -> list[SonarFrame]:
    """A survey's frames in the order a processing run walks them.

    The run used to iterate a bare `.all()`, whose order Postgres does not
    promise, so "frame 3 just finished" named nothing a client could look up.
    Ping time first (the order the towfish recorded them), then frame_id and
    the primary key so frames without a timestamp still sort the same way on
    every call. GET /surveys/{id}/frames returns this same list, and
    `frame_index` in the realtime events is a position in it.
    """
    return (
        db.query(SonarFrame)
        .filter(SonarFrame.survey_id == survey_id)
        .order_by(SonarFrame.timestamp.asc().nulls_last(), SonarFrame.frame_id.asc(), SonarFrame.id.asc())
        .all()
    )


def cancel_running_task(job_id: uuid.UUID) -> None:
    """Stop a job's background task outright, for when its survey is going away.

    `cancel_job` sets a co-operative flag that the frame loop checks between
    frames; that is the polite path and it leaves the job row CANCELLED. Here
    the row is about to be deleted, so there is nothing to co-operate with --
    the task must not get another chance to write to it.
    """
    _cancel_flags.discard(str(job_id))
    task = _running_tasks.pop(str(job_id), None)
    if task and not task.done():
        task.cancel()


def start_processing(
    db: Session, survey_id: uuid.UUID, force_restart: bool = False
) -> ProcessingJob:
    """Start a detection job for a survey.

    Idempotent against a job already RUNNING: that one is returned instead of
    starting a duplicate (spec section 17 - refresh must not restart
    processing).

    Idempotent against a job already FINISHED too, and that half was missing.
    Scoring a survey twice does not replace its detections, it appends a second
    full set: three runs of the same 40-frame survey left 15 detections, three
    identical copies at each of five positions, and duplicated the map pins,
    the review queue and every row of the report. So a survey that already has
    detections is refused unless the caller explicitly asks to redo it.

    `force_restart=True` DELETES the survey's existing detections first, and
    that is not a cheap thing to do: detection_reviews cascade off detections,
    so it discards the operator's accept/reject decisions along with them. It
    is the caller's call to make, which is why it is a flag and not a default.
    """
    # Same lock the per-file delete takes, so the two cannot interleave: a
    # delete that has already decided "nothing is running" must not have a job
    # created under it. See survey_service.lock_survey_or_404.
    from app.services import survey_service

    survey_service.lock_survey_or_404(db, survey_id)

    existing = get_active_job_for_survey(db, survey_id)
    if existing:
        return existing

    already = db.query(Detection).filter(Detection.survey_id == survey_id).count()
    if already:
        if not force_restart:
            raise ApiError(
                409,
                "ALREADY_PROCESSED",
                f"This survey already has {already} detection(s) from an earlier "
                f"run. Processing it again would add a second copy of every one "
                f"rather than replacing them. Send force_restart=true to discard "
                f"the existing detections -- and note that also discards any "
                f"review decisions made on them.",
            )
        deleted = (
            db.query(Detection)
            .filter(Detection.survey_id == survey_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        logger.info("force_restart: discarded %s detection(s) for survey %s", deleted, survey_id)

    frames_total = db.query(SonarFrame).filter(SonarFrame.survey_id == survey_id).count()

    job = ProcessingJob(survey_id=survey_id, frames_total=frames_total)
    db.add(job)
    db.commit()
    db.refresh(job)

    task = asyncio.create_task(_run_job(job.id))
    _running_tasks[str(job.id)] = task
    return job


def cancel_job(db: Session, job_id: uuid.UUID) -> ProcessingJob:
    job = get_job_or_404(db, job_id)
    if job.status not in ACTIVE_JOB_STATUSES:
        return job
    _cancel_flags.add(str(job_id))
    return job


async def _emit(survey_id: str, event: str, payload: dict) -> None:
    try:
        await manager.broadcast(survey_id, event, payload)
    except Exception:
        logger.exception("Failed to broadcast realtime event %s", event)


async def _run_job(job_id: uuid.UUID) -> None:
    db = db_module.SessionLocal()
    try:
        job = db.get(ProcessingJob, job_id)
        if not job:
            return
        survey_id = job.survey_id
        survey = db.get(Survey, survey_id)

        job.status = JobStatus.VALIDATING
        job.stage = JobStage.VALIDATING
        job.started_at = datetime.now(timezone.utc)
        if survey:
            survey.status = SurveyStatus.PROCESSING
        db.commit()
        await _emit(str(survey_id), "job.updated", {"job_id": str(job_id), "status": job.status, "stage": job.stage})

        frames = survey_frames_in_order(db, survey_id)
        adapter: AIServiceAdapter = get_ai_adapter()

        for stage in (JobStage.DECODING, JobStage.PREPROCESSING):
            job.stage = stage
            db.commit()
            await _emit(str(survey_id), "job.updated", {"job_id": str(job_id), "status": job.status, "stage": job.stage})
            await asyncio.sleep(0.05)

        job.status = JobStatus.PROCESSING

        for frame_index, frame in enumerate(frames):
            if str(job_id) in _cancel_flags:
                job.status = JobStatus.CANCELLED
                job.completed_at = datetime.now(timezone.utc)
                # Without this the survey reads PROCESSING forever. Frames that
                # finished before the cancel keep their detections, so a
                # cancel after progress is a partial result, not a fresh one.
                if survey:
                    survey.status = SurveyStatus.PARTIAL if job.frames_processed > 0 else SurveyStatus.UPLOADED
                db.commit()
                await _emit(str(survey_id), "job.updated", {"job_id": str(job_id), "status": job.status, "stage": job.stage})
                _cancel_flags.discard(str(job_id))
                return

            for stage in (JobStage.DETECTION, JobStage.VERIFICATION, JobStage.CALIBRATION, JobStage.GEOTAGGING):
                job.stage = stage
                db.commit()
                await asyncio.sleep(0.02)

            try:
                metadata = AIFrameMetadata(
                    timestamp=frame.timestamp.isoformat() if frame.timestamp else None,
                    latitude=frame.latitude,
                    longitude=frame.longitude,
                    heading=frame.heading,
                    depth=frame.depth,
                    range=frame.range,
                    # Sonar geometry. Passing these is what lets the AI turn a
                    # bounding box into a coordinate; without them it reports
                    # the detection with localization "none" rather than
                    # guessing, and the map draws a track with no markers.
                    # NULL on image uploads, which never had ping headers.
                    nadir_col=frame.nadir_col,
                    range_resolution_m=frame.range_resolution_m,
                    altitude_m=frame.altitude_m,
                    along_track_res_m=frame.along_track_res_m,
                    layback_m=frame.layback_m,
                    nadir_row=frame.nadir_row,
                )
                # Off the event loop. Called directly, inference blocked every
                # other request for the whole run: frame images the processing
                # page needs for its waterfall took 0.6-1.1 s instead of
                # 0.12 s (measured 29 Sep 2026), so the first run showed
                # "LOADING RETURNS" while the towfish ran ahead of its pictures.
                result = await asyncio.to_thread(
                    _analyze,
                    adapter,
                    survey_id=str(survey_id),
                    frame_id=frame.frame_id,
                    image_path=frame.image_reference,
                    metadata=metadata,
                )

                frame_warnings = list(result.warnings or [])
                if frame_warnings:
                    job.ai_warnings = merge_warnings(job.ai_warnings, frame_warnings)

                job.stage = JobStage.SAVING
                for ai_detection in result.detections:
                    try:
                        detection = detection_service.persist_ai_detection(db, survey_id, frame, ai_detection)
                        job.detections_found += 1
                        db.commit()
                        await _emit(
                            str(survey_id),
                            "detection.created",
                            {"detection_id": str(detection.id), "frame_index": frame_index},
                        )
                    except detection_service.DetectionValidationError as exc:
                        logger.warning("Rejected invalid AI detection for frame %s: %s", frame.frame_id, exc.reason)
                        db.rollback()

                job.frames_processed += 1
                frame_failed = False
            except Exception:
                logger.exception("Frame processing failed for %s", frame.frame_id)
                job.frames_failed += 1
                frame_failed = True
                frame_warnings = []

            job.progress = int(((job.frames_processed + job.frames_failed) / max(job.frames_total, 1)) * 100)
            db.commit()
            await _emit(
                str(survey_id),
                "frame.processed",
                {
                    "job_id": str(job_id),
                    "frames_processed": job.frames_processed,
                    "frames_failed": job.frames_failed,
                    "progress": job.progress,
                    # Which frame just finished, so the processing page can
                    # paint that frame (or mark it failed) rather than guess.
                    # frame_index is its position in survey_frames_in_order().
                    "frame_index": frame_index,
                    "frame_id": str(frame.id),
                    "failed": frame_failed,
                    # The AI's reasons for anything odd on this frame.
                    "warnings": frame_warnings,
                },
            )

        job.stage = JobStage.DONE
        job.completed_at = datetime.now(timezone.utc)
        if job.frames_failed == 0:
            job.status = JobStatus.COMPLETED
            if survey:
                survey.status = SurveyStatus.COMPLETED
        elif job.frames_processed > 0:
            job.status = JobStatus.PARTIAL
            if survey:
                survey.status = SurveyStatus.PARTIAL
        else:
            job.status = JobStatus.FAILED
            job.error_summary = "All frames failed processing."
            if survey:
                survey.status = SurveyStatus.FAILED
        db.commit()
        await _emit(str(survey_id), "job.updated", {"job_id": str(job_id), "status": job.status, "stage": job.stage})
    except Exception:
        logger.exception("Processing job %s crashed", job_id)
        db.rollback()
        job = db.get(ProcessingJob, job_id)
        if job:
            job.status = JobStatus.FAILED
            job.error_summary = "Processing job failed unexpectedly."
            job.completed_at = datetime.now(timezone.utc)
            survey = db.get(Survey, job.survey_id)
            if survey:
                survey.status = SurveyStatus.FAILED
            db.commit()
            # The page is waiting on the socket; without this it spins forever.
            try:
                await _emit(str(job.survey_id), "job.updated", {"job_id": str(job_id), "status": job.status, "stage": job.stage})
            except Exception:
                logger.exception("Could not broadcast failure of job %s", job_id)
    finally:
        _running_tasks.pop(str(job_id), None)
        db.close()
