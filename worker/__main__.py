import argparse
import os
import shutil
import tempfile
from pathlib import Path
from time import sleep
from uuid import UUID
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from backend.archive import ARCHIVE_FILES, ArchiveError, check_entries
from backend.config import Settings, database_engine
from backend.service import Service
from backend.tables import analysis_runs, processing_jobs, trips


def extract_archive(archive: Path, target: Path, max_bytes: int) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive) as bundle, tempfile.TemporaryDirectory(dir=target) as scratch:
        check_entries(bundle, max(max_bytes, archive.stat().st_size))
        for name in ARCHIVE_FILES:
            with bundle.open(name) as source, (Path(scratch) / name).open("wb") as output:
                shutil.copyfileobj(source, output, length=1024**2)
                output.flush()
                os.fsync(output.fileno())
        for name in ARCHIVE_FILES:
            os.replace(Path(scratch) / name, target / name)


def prepare_next(settings: Settings, engine: Engine) -> tuple[UUID, str] | None:
    with engine.begin() as connection:
        job = connection.execute(
            select(processing_jobs.c.id, processing_jobs.c.run_id, trips.c.id.label("trip_id"), trips.c.archive_path)
            .join(trips, trips.c.id == processing_jobs.c.trip_id)
            .where(processing_jobs.c.status == "QUEUED", processing_jobs.c.stage == "extracting")
            .order_by(processing_jobs.c.created_at, processing_jobs.c.id)
            .limit(1)
            .with_for_update(of=processing_jobs, skip_locked=True)
        ).mappings().one_or_none()
        if job is None:
            return None
        target = settings.storage_dir / "trips" / str(job["trip_id"])
        try:
            extract_archive(settings.storage_dir / job["archive_path"], target, settings.max_archive_bytes)
        except (ArchiveError, BadZipFile, EOFError, OSError, ZlibError):
            changes = {"status": "FAILED", "stage": "extracting", "error_code": "archive_extraction_failed"}
            if job["run_id"] is not None:
                connection.execute(update(analysis_runs).where(analysis_runs.c.id == job["run_id"]).values(
                    status="FAILED", error_code="archive_extraction_failed",
                ))
        else:
            changes = {"stage": "ready_for_detection", "error_code": None}
        connection.execute(update(processing_jobs).where(processing_jobs.c.id == job["id"]).values(
            attempts=processing_jobs.c.attempts + 1, **changes,
        ))
        return job["trip_id"], changes["stage"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Подготовить поездки и запустить обнаружение дефектов.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Обработать один цикл очереди.")
    mode.add_argument("--watch", action="store_true", help="Ожидать новых поездок после опустошения очереди.")
    parser.add_argument("--model", type=Path, help="ONNX-веса четырёхклассового детектора.")
    parser.add_argument("--fps", type=int, choices=range(1, 16), default=5)
    parser.add_argument("--max-gap-ms", type=int, default=600)
    parser.add_argument("--min-track-hits", type=int, default=1)
    parser.add_argument("--confidence", type=float, default=0.25)
    parser.add_argument("--match-iou", type=float, default=0.25)
    parser.add_argument("--nms-iou", type=float, default=0.45)
    args = parser.parse_args()
    if args.max_gap_ms < 1 or args.min_track_hits < 1 or not all(
        0 < threshold < 1 for threshold in (args.confidence, args.match_iou, args.nms_iou)
    ):
        parser.error("Некорректные параметры трекинга или порогов.")
    detector = None
    if args.model is not None:
        from worker.analysis import detect_next
        from worker.detection import RoadDetector

        detector = RoadDetector(args.model, args.confidence, args.nms_iou)
    settings = Settings.from_env()
    engine = database_engine(settings.database_url)
    service = Service(settings, engine)
    try:
        while True:
            service.retry_trip_cleanup()
            prepared = prepare_next(settings, engine)
            if prepared:
                print(f"{prepared[0]}: {prepared[1]}", flush=True)
            detected = None
            if detector is not None:
                detected = detect_next(
                    settings, engine, detector, sample_fps=args.fps, gap_ms=args.max_gap_ms,
                    match_iou=args.match_iou, min_hits=args.min_track_hits,
                )
                if detected:
                    print(f"{detected[0]}: {detected[1]}", flush=True)
            if args.once:
                break
            if prepared is None and detected is None:
                if not args.watch:
                    break
                sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
