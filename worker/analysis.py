import logging
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import cv2
from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.engine import Engine

from backend.config import Settings
from backend.tables import analysis_runs, gps_points, observations, processing_jobs, trips
from worker.detection import RoadDetector, Track, Tracker, video_frames
from worker.geotag import LocationTimeline


LEASE_DURATION = timedelta(minutes=2)
logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


def lease_job(engine: Engine, lease_id: UUID, model_sha256: str | None = None):
    with engine.begin() as connection:
        job = connection.execute(
            select(processing_jobs.c.id, processing_jobs.c.trip_id, processing_jobs.c.run_id, trips.c.archive_metadata)
            .join(trips, trips.c.id == processing_jobs.c.trip_id)
            .outerjoin(analysis_runs, analysis_runs.c.id == processing_jobs.c.run_id)
            .where(or_(
                and_(processing_jobs.c.status == "QUEUED", processing_jobs.c.stage == "ready_for_detection"),
                and_(processing_jobs.c.status == "PROCESSING", processing_jobs.c.stage == "detecting",
                     processing_jobs.c.lease_until < func.now()),
            ), or_(analysis_runs.c.requested_model_sha256.is_(None), analysis_runs.c.requested_model_sha256 == model_sha256))
            .order_by(processing_jobs.c.created_at, processing_jobs.c.id)
            .limit(1)
            .with_for_update(of=processing_jobs, skip_locked=True)
        ).mappings().one_or_none()
        if job is not None:
            connection.execute(update(processing_jobs).where(processing_jobs.c.id == job["id"]).values(
                status="PROCESSING", stage="detecting", progress=0, lease_id=lease_id,
                lease_until=func.now() + LEASE_DURATION, error_code=None,
                attempts=processing_jobs.c.attempts + 1,
            ))
            if job["run_id"] is not None:
                connection.execute(update(analysis_runs).where(analysis_runs.c.id == job["run_id"]).values(
                    status="PROCESSING", error_code=None,
                ))
        return job


def update_owned_job(engine: Engine, job_id: UUID, lease_id: UUID, **changes) -> None:
    with engine.begin() as connection:
        row = connection.execute(update(processing_jobs).where(
            processing_jobs.c.id == job_id, processing_jobs.c.lease_id == lease_id,
        ).values(**changes).returning(processing_jobs.c.run_id)).one_or_none()
        if row is None:
            raise LeaseLost()
        if row.run_id is not None and changes.get("status") == "FAILED":
            connection.execute(update(analysis_runs).where(analysis_runs.c.id == row.run_id).values(
                status="FAILED", error_code=changes["error_code"],
            ))


def write_observation(
    stage: Path, track: Track, geo: LocationTimeline, trip_id: UUID, model_sha256: str,
) -> dict:
    observation_id = uuid4()
    directory = stage / str(observation_id)
    directory.mkdir()
    marked = track.best_image.copy()
    x1, y1, x2, y2 = track.best.bbox
    cv2.rectangle(marked, (x1, y1), (x2 - 1, y2 - 1), (30, 178, 255), 2)
    cv2.putText(
        marked, f"{track.best.code} {track.best.confidence:.2f}", (x1, max(16, y1 - 6)),
        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (30, 178, 255), 2, cv2.LINE_AA,
    )
    for name, image in (("original.jpg", track.best_image), ("annotated.jpg", marked)):
        encoded, data = cv2.imencode(".jpg", image)
        if not encoded:
            raise OSError("Could not encode an observation frame")
        (directory / name).write_bytes(data.tobytes())
    return {
        "id": observation_id, "trip_id": trip_id, "best_pts_us": track.best_pts,
        "detection": {
            "class_code": track.best.code, "confidence": track.best.confidence,
            "bbox": list(track.best.bbox), "first_pts_us": track.first_pts, "last_pts_us": track.last_pts,
            "hits": track.hits, "model_sha256": model_sha256, "review_status": "needs_review",
            **geo.at(track.best_pts),
        },
    }


def detect_next(
    settings: Settings, engine: Engine, detector: RoadDetector, *,
    sample_fps: int = 5, gap_ms: int = 600, match_iou: float = 0.25, min_hits: int = 1,
) -> tuple[UUID, str] | None:
    lease_id = uuid4()
    job = lease_job(engine, lease_id, detector.model_sha256)
    if job is None:
        return None
    trip_id = job["trip_id"]
    try:
        with engine.connect() as connection:
            points = [dict(row) for row in connection.execute(
                select(gps_points).where(gps_points.c.trip_id == trip_id)
            ).mappings()]
        recording = job["archive_metadata"]["recording"]
        geo = LocationTimeline(points, recording)
        path = settings.storage_dir / "trips" / str(trip_id) / "video.mp4"
        destination = settings.storage_dir / "observations"
        destination.mkdir(parents=True, exist_ok=True)
        tracker = Tracker(gap_ms * 1000, match_iou, min_hits)
        with tempfile.TemporaryDirectory(dir=destination) as scratch:
            stage = Path(scratch)
            results = []
            last_update = monotonic()
            processed = False
            for pts, frame in video_frames(path, round(1_000_000 / sample_fps), recording["rotation_deg"]):
                processed = True
                for track in tracker.add(pts, frame, detector.detect(frame)):
                    results.append(write_observation(stage, track, geo, trip_id, detector.model_sha256))
                if monotonic() - last_update >= 10:
                    position_ms = (pts - recording["first_pts_us"]) / 1000
                    progress = max(0, min(99, round(100 * position_ms / recording["duration_ms"])))
                    update_owned_job(
                        engine, job["id"], lease_id, progress=progress,
                        lease_until=func.now() + LEASE_DURATION,
                    )
                    last_update = monotonic()
            if not processed:
                raise ValueError("Видеофайл не содержит кадров с PTS")
            for track in tracker.finish():
                results.append(write_observation(stage, track, geo, trip_id, detector.model_sha256))
            publish(engine, job["id"], lease_id, detector.model_sha256, results, stage, destination)
    except LeaseLost:
        return trip_id, "lease_lost"
    except Exception as error:
        logger.error("Detection failed for %s (%s).", trip_id, type(error).__name__)
        try:
            update_owned_job(
                engine, job["id"], lease_id, status="FAILED", error_code="detection_failed",
                lease_id=None, lease_until=None,
            )
        except LeaseLost:
            return trip_id, "lease_lost"
        return trip_id, "detection_failed"
    return trip_id, "completed"


def publish(
    engine: Engine, job_id: UUID, lease_id: UUID, model_sha256: str,
    results: list[dict], stage: Path, destination: Path,
):
    with engine.begin() as connection:
        job = connection.execute(select(processing_jobs.c.lease_id, processing_jobs.c.run_id, processing_jobs.c.trip_id).where(
            processing_jobs.c.id == job_id,
        ).with_for_update()).one()
        if job.lease_id != lease_id:
            raise LeaseLost()
        for result in results:
            name = str(result["id"])
            os.replace(stage / name, destination / name)
        if results:
            connection.execute(insert(observations), [result | {"run_id": job.run_id} for result in results])
        if job.run_id is not None:
            connection.execute(update(trips).where(trips.c.id == job.trip_id).values(active_run_id=job.run_id))
            connection.execute(update(analysis_runs).where(analysis_runs.c.id == job.run_id).values(
                status="COMPLETED", model_sha256=model_sha256, error_code=None,
            ))
        connection.execute(update(processing_jobs).where(processing_jobs.c.id == job_id).values(
            status="COMPLETED", stage="completed", progress=100, lease_id=None, lease_until=None,
        ))
