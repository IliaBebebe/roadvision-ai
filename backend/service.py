import hashlib
import logging
import os
import shutil
import tempfile
from datetime import datetime
from itertools import batched
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import delete, func, insert, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine, RowMapping

from backend.archive import ArchiveError, ValidatedArchive, validate_archive
from backend.config import Settings
from backend.errors import ApiError
from backend.tables import (
    analysis_runs, defects, gps_points, observation_reviews, observations, processing_jobs, trip_deletions, trips,
    upload_chunks, upload_sessions,
)


logger = logging.getLogger(__name__)
TRACK_GAP_NS = 3_000_000_000
JOB_STATUSES = ("QUEUED", "PROCESSING", "COMPLETED", "FAILED")
OBSERVATION_CLASSES = ("D00", "D10", "D20", "D40")
PENDING_REVIEW_STATUSES = ("needs_review", "auto_detected")


class Service:
    def __init__(self, settings: Settings, engine: Engine):
        self.settings = settings
        self.engine = engine
        self.storage_dir = settings.storage_dir.resolve()

    def start_upload(self, trip_id: UUID, filename: str, size: int, sha256: str, device_id: UUID | None = None) -> dict:
        if filename != f"trip_{trip_id}.zip":
            raise ApiError(422, "invalid_filename", "Имя архива должно совпадать с UUID поездки.")
        if size > self.settings.max_archive_bytes:
            raise ApiError(413, "archive_too_large", "Архив превышает лимит сервера.")
        sha256 = sha256.lower()
        with self.engine.begin() as connection:
            connection.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(trip_id), 0))))
            if connection.scalar(select(trip_deletions.c.trip_id).where(trip_deletions.c.trip_id == trip_id)) is not None:
                raise ApiError(409, "trip_deleted", "Эта поездка удалена.")
            connection.execute(
                pg_insert(upload_sessions).values(
                    id=uuid4(), trip_id=trip_id, device_id=device_id, total_size=size, sha256=sha256,
                    chunk_size_bytes=self.settings.chunk_size_bytes, status="RECEIVING",
                ).on_conflict_do_nothing(index_elements=[upload_sessions.c.trip_id])
            )
            upload = connection.execute(
                select(upload_sessions).where(upload_sessions.c.trip_id == trip_id).with_for_update()
            ).mappings().one()
            if device_id is not None and upload["device_id"] != device_id:
                raise ApiError(409, "trip_conflict", "Для этого UUID уже существует другая загрузка.")
            if (upload["sha256"], upload["total_size"]) != (sha256, size):
                raise ApiError(409, "trip_conflict", "Для этого UUID уже указан другой архив.")
            return self.snapshot(connection, upload)

    def upload_row(
        self, connection: Connection, upload_id: UUID, device_id: UUID | None = None, *, lock: bool = False,
    ) -> RowMapping:
        query = select(upload_sessions).where(upload_sessions.c.id == upload_id)
        if device_id is not None:
            query = query.where(upload_sessions.c.device_id == device_id)
        if lock:
            query = query.with_for_update()
        upload = connection.execute(query).mappings().one_or_none()
        if upload is None:
            raise ApiError(404, "upload_not_found", "Сессия загрузки не найдена.")
        return upload

    def chunk_dir(self, trip_id: UUID) -> Path:
        return self.storage_dir / "incoming" / str(trip_id) / "chunks"

    @staticmethod
    def chunk_count(upload: RowMapping) -> int:
        return (upload["total_size"] - 1) // upload["chunk_size_bytes"] + 1

    def chunk_size(self, upload: RowMapping, index: int) -> int:
        if not 0 <= index < self.chunk_count(upload):
            raise ApiError(422, "invalid_chunk_index", "Индекс чанка вне диапазона.")
        size = upload["chunk_size_bytes"]
        return min(size, upload["total_size"] - index * size)

    def missing_chunks(self, connection: Connection, upload: RowMapping) -> list[int]:
        if upload["status"] == "ACCEPTED":
            return []
        received = set(connection.scalars(
            select(upload_chunks.c.index).where(upload_chunks.c.upload_id == upload["id"])
        ))
        directory = self.chunk_dir(upload["trip_id"])
        return [
            index for index in range(self.chunk_count(upload))
            if index not in received or not (directory / f"{index}.part").is_file()
        ]

    def snapshot(self, connection: Connection, upload: RowMapping) -> dict:
        return {
            "upload_id": upload["id"],
            "trip_id": upload["trip_id"],
            "chunk_size_bytes": upload["chunk_size_bytes"],
            "missing_chunk_indices": self.missing_chunks(connection, upload),
            "status": upload["status"],
        }

    def upload_status(self, upload_id: UUID, device_id: UUID | None = None) -> dict:
        with self.engine.connect() as connection:
            return self.snapshot(connection, self.upload_row(connection, upload_id, device_id))

    def chunk_destination(self, upload_id: UUID, index: int, device_id: UUID | None = None) -> tuple[Path, int]:
        with self.engine.connect() as connection:
            upload = self.upload_row(connection, upload_id, device_id)
            return self.chunk_dir(upload["trip_id"]), self.chunk_size(upload, index)

    def save_chunk(self, upload_id: UUID, index: int, scratch: Path, sha256: str, device_id: UUID | None = None) -> dict:
        with self.engine.begin() as connection:
            upload = self.upload_row(connection, upload_id, device_id, lock=True)
            size = self.chunk_size(upload, index)
            current = connection.execute(
                select(upload_chunks.c.sha256).where(
                    upload_chunks.c.upload_id == upload_id, upload_chunks.c.index == index
                )
            ).scalar_one_or_none()
            if current is not None and current != sha256:
                raise ApiError(409, "chunk_conflict", "Этот чанк уже принят с другим содержимым.")
            if upload["status"] == "RECEIVING":
                target = self.chunk_dir(upload["trip_id"]) / f"{index}.part"
                if current is None or not target.is_file():
                    os.replace(scratch, target)
                if current is None:
                    connection.execute(insert(upload_chunks).values(
                        upload_id=upload_id, index=index, size_bytes=size, sha256=sha256,
                    ))
            return self.snapshot(connection, upload)

    def assemble(self, upload: RowMapping, path: Path) -> bool:
        digest = hashlib.sha256()
        total = 0
        chunks = self.chunk_dir(upload["trip_id"])
        with path.open("wb") as target:
            for index in range(self.chunk_count(upload)):
                with (chunks / f"{index}.part").open("rb") as source:
                    while block := source.read(1024**2):
                        total += len(block)
                        if total > upload["total_size"]:
                            return False
                        digest.update(block)
                        target.write(block)
            target.flush()
            os.fsync(target.fileno())
        return total == upload["total_size"] and digest.hexdigest() == upload["sha256"]

    def record_trip(self, connection: Connection, upload: RowMapping, archive: ValidatedArchive) -> None:
        trip_id = upload["trip_id"]
        connection.execute(insert(trips).values(
            id=trip_id, archive_path=f"archives/{trip_id}.zip",
            archive_sha256=upload["sha256"],
            recorded_at=datetime.fromisoformat(archive.metadata["created_at_utc"]),
            archive_metadata=archive.metadata,
        ))
        for group in batched(enumerate(archive.gps_points), 1000):
            connection.execute(insert(gps_points), [
                {"trip_id": trip_id, "sequence": sequence, **point} for sequence, point in group
            ])
        connection.execute(insert(processing_jobs).values(
            id=uuid4(), trip_id=trip_id, status="QUEUED", stage="extracting",
        ))
        connection.execute(
            update(upload_sessions).where(upload_sessions.c.id == upload["id"]).values(status="ACCEPTED")
        )

    def complete_upload(self, upload_id: UUID, device_id: UUID | None = None) -> dict:
        matches = True
        with self.engine.begin() as connection:
            upload = self.upload_row(connection, upload_id, device_id, lock=True)
            trip_id = upload["trip_id"]
            if upload["status"] == "RECEIVING":
                missing = self.missing_chunks(connection, upload)
                if missing:
                    raise ApiError(409, "chunks_missing", "Загружены не все чанки.", {
                        "missing_chunk_indices": missing,
                    })
                target = self.storage_dir / "archives" / f"{trip_id}.zip"
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=target.parent) as work:
                    archive_path = Path(work) / "archive.zip"
                    matches = self.assemble(upload, archive_path)
                    if matches:
                        limit = max(self.settings.max_archive_bytes, upload["total_size"])
                        archive = validate_archive(archive_path, trip_id, limit)
                        self.record_trip(connection, upload, archive)
                        os.replace(archive_path, target)
                    else:
                        connection.execute(delete(upload_chunks).where(upload_chunks.c.upload_id == upload_id))
        if not matches:
            raise ApiError(422, "archive_hash_mismatch", "SHA-256 архива не совпадает. Отправьте чанки заново.")
        self.clean_chunks(trip_id)
        with self.engine.connect() as connection:
            status = connection.execute(
                select(processing_jobs.c.status).where(processing_jobs.c.trip_id == trip_id)
            ).scalar_one()
        return {"trip_id": trip_id, "status": status}

    def clean_chunks(self, trip_id: UUID) -> None:
        directory = self.chunk_dir(trip_id)
        try:
            for path in directory.glob("*.part"):
                path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove chunks for an accepted trip.")

    @staticmethod
    def trip_query():
        return select(
            trips.c.id.label("trip_id"), trips.c.recorded_at, trips.c.received_at,
            trips.c.archive_metadata, trips.c.active_run_id, processing_jobs.c.status, processing_jobs.c.stage,
            processing_jobs.c.progress, processing_jobs.c.error_code,
        ).join(processing_jobs, trips.c.id == processing_jobs.c.trip_id)

    @staticmethod
    def describe_trip(row: RowMapping) -> dict:
        metadata = row["archive_metadata"]
        return {
            "trip_id": row["trip_id"], "recorded_at": row["recorded_at"], "received_at": row["received_at"],
            "device_model": metadata["device"]["model"], "duration_ms": metadata["recording"]["duration_ms"],
            "gps_points_count": metadata["gps"]["points_count"], "synthetic": metadata.get("synthetic", False),
            "status": row["status"], "stage": row["stage"], "progress": row["progress"],
            "error_code": row["error_code"], "active_run_id": row["active_run_id"],
        }

    def list_trips(
        self, status: str | None, date_from: datetime | None, date_to: datetime | None,
        limit: int, offset: int, source: str,
    ) -> list[dict]:
        query = self.trip_query().where(self.trip_source_filter(source))
        if status is not None:
            query = query.where(processing_jobs.c.status == status)
        if date_from is not None:
            query = query.where(trips.c.recorded_at >= date_from)
        if date_to is not None:
            query = query.where(trips.c.recorded_at < date_to)
        query = query.order_by(trips.c.recorded_at.desc(), trips.c.id).limit(limit).offset(offset)
        with self.engine.connect() as connection:
            return [self.describe_trip(row) for row in connection.execute(query).mappings()]

    def get_trip(self, trip_id: UUID) -> dict:
        with self.engine.connect() as connection:
            row = connection.execute(self.trip_query().where(trips.c.id == trip_id)).mappings().one_or_none()
            if row is None:
                raise ApiError(404, "trip_not_found", "Поездка не найдена.")
            return self.describe_trip(row) | {"archive_metadata": row["archive_metadata"]}

    def get_track(self, trip_id: UUID) -> dict:
        self.get_trip(trip_id)
        with self.engine.connect() as connection:
            rows = connection.execute(select(
                gps_points.c.elapsed_realtime_ns, gps_points.c.lon, gps_points.c.lat,
            ).where(gps_points.c.trip_id == trip_id).order_by(gps_points.c.sequence)).all()
        segments = []
        segment = []
        previous_time = None
        for timestamp, lon, lat in rows:
            if previous_time is not None and timestamp - previous_time > TRACK_GAP_NS:
                if len(segment) >= 2:
                    segments.append(segment)
                segment = []
            segment.append([lon, lat])
            previous_time = timestamp
        if len(segment) >= 2:
            segments.append(segment)
        reason = None if segments else "insufficient_contiguous_points" if rows else "no_gps"
        return {"type": "MultiLineString", "coordinates": segments, "reason": reason}

    @staticmethod
    def dashboard_routes(selected_trips):
        time = gps_points.c.elapsed_realtime_ns
        point = func.ST_SetSRID(func.ST_MakePoint(gps_points.c.lon, gps_points.c.lat), 4326)
        order = {"partition_by": gps_points.c.trip_id, "order_by": gps_points.c.sequence}
        pairs = select(
            gps_points.c.trip_id, point.label("point"), func.lag(point).over(**order).label("previous_point"),
            (time - func.lag(time).over(**order)).label("gap_ns"),
        ).join(selected_trips, gps_points.c.trip_id == selected_trips.c.id).subquery()
        return select(
            func.count(pairs.c.trip_id.distinct()).label("trips_with_routes"),
            func.sum(func.ST_DistanceSphere(pairs.c.previous_point, pairs.c.point)).label("route_distance_m"),
        ).where(pairs.c.gap_ns <= TRACK_GAP_NS).subquery()

    @staticmethod
    def trip_source_filter(source: str):
        synthetic = trips.c.archive_metadata["synthetic"].as_boolean()
        if source == "field":
            return synthetic.is_not(True)
        if source == "test":
            return synthetic.is_(True)
        return true()

    def dashboard(self, source: str) -> dict:
        selected = select(trips.c.id, trips.c.active_run_id).where(self.trip_source_filter(source)).cte("dashboard_trips")
        trip_counts = select(
            func.count().label("trips_count"),
            *(func.count().filter(processing_jobs.c.status == status).label(status) for status in JOB_STATUSES),
        ).select_from(selected.join(processing_jobs, selected.c.id == processing_jobs.c.trip_id)).subquery()

        latest = self.latest_review()
        class_code, review_status = self.effective_review(latest)
        active = observations.c.run_id.is_not_distinct_from(selected.c.active_run_id)
        observation_counts = select(
            func.count().filter(active).label("observations_count"),
            func.count(observations.c.defect_id.distinct()).label("unique_defects_count"),
            func.count().filter(active, review_status.in_(PENDING_REVIEW_STATUSES)).label("pending_review_count"),
            *(func.count().filter(active, class_code == code).label(code) for code in OBSERVATION_CLASSES),
        ).select_from(
            observations.join(selected, observations.c.trip_id == selected.c.id).outerjoin(latest, true()),
        ).subquery()
        routes = self.dashboard_routes(selected)
        # Read all aggregates in one statement so a concurrent review or upload cannot split the snapshot.
        statement = select(trip_counts, observation_counts, routes).select_from(
            trip_counts.join(observation_counts, true()).join(routes, true()),
        )
        with self.engine.connect() as connection:
            counts = connection.execute(statement).mappings().one()
        return {
            "source": source,
            "trips_count": counts["trips_count"],
            "trips_by_status": {status: counts[status] for status in JOB_STATUSES},
            "trips_with_routes": counts["trips_with_routes"],
            "route_distance_m": counts["route_distance_m"],
            "observations_count": counts["observations_count"],
            "pending_review_count": counts["pending_review_count"],
            "observations_by_class": {code: counts[code] for code in OBSERVATION_CLASSES},
            "unique_defects_count": counts["unique_defects_count"],
        }

    @staticmethod
    def describe_observation(
        row: RowMapping, review: RowMapping | None = None, *, synthetic: bool, active_run_id: UUID | None,
    ) -> dict:
        base = f"/api/v1/observations/{row['id']}/images"
        detection = row["detection"]
        return {
            "id": row["id"], "trip_id": row["trip_id"], "best_pts_us": row["best_pts_us"],
            **detection, "detected_class_code": detection["class_code"],
            "defect_id": row["defect_id"], "synthetic": synthetic,
            "run_id": row["run_id"], "active": row["run_id"] == active_run_id,
            "class_code": review["class_code"] if review else detection["class_code"],
            "review_status": review["status"] if review else detection["review_status"],
            "original_image_url": f"{base}/original", "annotated_image_url": f"{base}/annotated",
        }

    @staticmethod
    def review_query():
        return select(observation_reviews).order_by(observation_reviews.c.sequence.desc())

    def latest_review(self):
        return (
            self.review_query().with_only_columns(observation_reviews.c.class_code, observation_reviews.c.status)
            .where(observation_reviews.c.observation_id == observations.c.id).correlate(observations)
            .limit(1).lateral()
        )

    @staticmethod
    def effective_review(latest):
        return (
            func.coalesce(latest.c.class_code, observations.c.detection["class_code"].astext),
            func.coalesce(latest.c.status, observations.c.detection["review_status"].astext),
        )

    def review_queue(self, source: str, class_filter: str | None, limit: int, offset: int) -> dict:
        latest = self.latest_review()
        class_code, review_status = self.effective_review(latest)
        query = select(
            observations.c.id, observations.c.trip_id, observations.c.best_pts_us, trips.c.recorded_at,
            trips.c.archive_metadata["device"]["model"].astext.label("device_model"),
            func.coalesce(trips.c.archive_metadata["synthetic"].as_boolean(), False).label("synthetic"),
            class_code.label("class_code"), review_status.label("review_status"),
        ).select_from(
            observations.join(trips, observations.c.trip_id == trips.c.id).outerjoin(latest, true()),
        ).where(self.trip_source_filter(source), review_status.in_(PENDING_REVIEW_STATUSES),
                observations.c.run_id.is_not_distinct_from(trips.c.active_run_id))
        if class_filter is not None:
            query = query.where(class_code == class_filter)
        query = query.order_by(trips.c.received_at, trips.c.id, observations.c.best_pts_us, observations.c.id)
        with self.engine.connect() as connection:
            rows = connection.execute(query.limit(limit + 1).offset(offset)).mappings().all()
        return {"items": rows[:limit], "has_more": len(rows) > limit}

    def get_observations(self, trip_id: UUID, include_history: bool = False) -> list[dict]:
        latest = self.latest_review()
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            row = connection.execute(self.trip_query().where(trips.c.id == trip_id)).mappings().one_or_none()
            if row is None:
                raise ApiError(404, "trip_not_found", "Поездка не найдена.")
            trip = self.describe_trip(row)
            query = select(observations, latest.c.class_code, latest.c.status).select_from(
                observations.outerjoin(latest, true()),
            ).where(observations.c.trip_id == trip_id)
            if not include_history:
                query = query.where(observations.c.run_id.is_not_distinct_from(trip["active_run_id"]))
            rows = connection.execute(
                query.order_by(observations.c.best_pts_us, observations.c.id),
            ).mappings()
            return [self.describe_observation(row, row if row["status"] is not None else None,
                                              synthetic=trip["synthetic"], active_run_id=trip["active_run_id"]) for row in rows]

    def reprocess(self, trip_id: UUID, request_id: UUID, expected_model: str | None) -> dict:
        with self.engine.begin() as connection:
            job = connection.execute(select(processing_jobs).where(
                processing_jobs.c.trip_id == trip_id,
            ).with_for_update()).mappings().one_or_none()
            if job is None:
                raise ApiError(404, "trip_not_found", "Поездка не найдена.")
            existing = connection.execute(select(analysis_runs).where(
                analysis_runs.c.id == request_id,
            )).mappings().one_or_none()
            if existing is not None:
                if (existing["trip_id"], existing["requested_model_sha256"]) != (trip_id, expected_model):
                    raise ApiError(409, "reprocess_conflict", "Этот идентификатор уже использован для другого прогона.")
                return dict(existing)
            if job["status"] in ("QUEUED", "PROCESSING"):
                raise ApiError(409, "trip_processing", "Поездка уже в очереди или обрабатывается.")
            run = connection.execute(pg_insert(analysis_runs).values(
                id=request_id, trip_id=trip_id, requested_model_sha256=expected_model, status="QUEUED",
            ).on_conflict_do_nothing(index_elements=[analysis_runs.c.id]).returning(analysis_runs)).mappings().one_or_none()
            if run is None:
                raise ApiError(409, "reprocess_conflict", "Этот идентификатор уже использован для другого прогона.")
            connection.execute(update(processing_jobs).where(processing_jobs.c.id == job["id"]).values(
                run_id=request_id, status="QUEUED", stage="extracting", progress=0, attempts=0,
                error_code=None, lease_id=None, lease_until=None,
            ))
            return dict(run)

    def list_analysis_runs(self, trip_id: UUID, limit: int, offset: int) -> list[dict]:
        self.get_trip(trip_id)
        with self.engine.connect() as connection:
            rows = connection.execute(select(analysis_runs).where(analysis_runs.c.trip_id == trip_id)
                                      .order_by(analysis_runs.c.created_at.desc(), analysis_runs.c.id)
                                      .limit(limit).offset(offset)).mappings()
            return [dict(row) for row in rows]

    def delete_trip(self, trip_id: UUID) -> dict:
        with self.engine.begin() as connection:
            # Serialize with upload initialization even when the upload row is absent.
            connection.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(trip_id), 0))))
            connection.execute(select(upload_sessions.c.id).where(
                upload_sessions.c.trip_id == trip_id,
            ).with_for_update()).one_or_none()
            exists = connection.scalar(select(trip_deletions.c.trip_id).where(trip_deletions.c.trip_id == trip_id))
            if exists is None:
                job = connection.execute(select(processing_jobs.c.status).where(
                    processing_jobs.c.trip_id == trip_id,
                ).with_for_update()).one_or_none()
                if job is None:
                    raise ApiError(404, "trip_not_found", "Поездка не найдена.")
                elif job.status == "PROCESSING":
                    raise ApiError(409, "trip_processing", "Дождитесь окончания обработки поездки.")
                else:
                    ids = connection.scalars(select(observations.c.id).where(
                        observations.c.trip_id == trip_id,
                    ).with_for_update()).all()
                    connection.execute(insert(trip_deletions).values(trip_id=trip_id, observation_ids=[str(value) for value in ids]))
                    connection.execute(update(trips).where(trips.c.id == trip_id).values(active_run_id=None))
                    connection.execute(delete(observations).where(observations.c.trip_id == trip_id))
                    connection.execute(delete(processing_jobs).where(processing_jobs.c.trip_id == trip_id))
                    connection.execute(delete(analysis_runs).where(analysis_runs.c.trip_id == trip_id))
                    connection.execute(delete(trips).where(trips.c.id == trip_id))
                    connection.execute(delete(upload_sessions).where(upload_sessions.c.trip_id == trip_id))
        deleted = self.clean_deleted_trip(trip_id)
        return {"trip_id": trip_id, "status": "DELETED" if deleted else "PENDING"}

    def clean_deleted_trip(self, trip_id: UUID) -> bool:
        with self.engine.begin() as connection:
            row = connection.execute(select(trip_deletions).where(
                trip_deletions.c.trip_id == trip_id,
            ).with_for_update()).mappings().one()
            if row["removed_at"] is not None:
                return True
            directories = [self.storage_dir / kind / str(trip_id) for kind in ("incoming", "trips")]
            directories.extend(self.storage_dir / "observations" / str(UUID(value)) for value in row["observation_ids"])
            archive = self.storage_dir / "archives" / f"{trip_id}.zip"
            try:
                if archive.parent.resolve() != archive.parent:
                    raise OSError("Unexpected archive path")
                for directory in directories:
                    if not directory.is_relative_to(self.storage_dir) or directory.resolve() != directory or directory.is_symlink():
                        raise OSError("Unexpected cleanup path")
                    try:
                        shutil.rmtree(directory)
                    except FileNotFoundError:
                        pass
                archive.unlink(missing_ok=True)
            except OSError:
                return False
            connection.execute(update(trip_deletions).where(trip_deletions.c.trip_id == trip_id)
                               .values(observation_ids=[], removed_at=func.now()))
            return True

    def retry_trip_cleanup(self) -> None:
        with self.engine.connect() as connection:
            pending = connection.scalars(select(trip_deletions.c.trip_id).where(
                trip_deletions.c.removed_at.is_(None),
            ).order_by(trip_deletions.c.requested_at).limit(20)).all()
        for trip_id in pending:
            self.clean_deleted_trip(trip_id)

    @staticmethod
    def observation_row(connection: Connection, observation_id: UUID, *, lock: bool = False) -> RowMapping:
        query = select(observations).where(observations.c.id == observation_id)
        if lock:
            query = query.with_for_update()
        row = connection.execute(query).mappings().one_or_none()
        if row is None:
            raise ApiError(404, "observation_not_found", "Наблюдение не найдено.")
        return row

    def get_observation(self, observation_id: UUID) -> dict:
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            row = self.observation_row(connection, observation_id)
            trip = connection.execute(select(trips.c.archive_metadata, trips.c.active_run_id).where(
                trips.c.id == row["trip_id"],
            )).one()
            reviews = connection.execute(self.review_query().where(
                observation_reviews.c.observation_id == observation_id,
            )).mappings().all()
            result = self.describe_observation(row, reviews[0] if reviews else None,
                                               synthetic=trip.archive_metadata.get("synthetic", False),
                                               active_run_id=trip.active_run_id)
            return result | {"reviews": reviews}

    def get_observation_image(self, observation_id: UUID, kind: str) -> Path:
        with self.engine.connect() as connection:
            self.observation_row(connection, observation_id)
        asset = self.storage_dir / "observations" / str(observation_id) / f"{kind}.jpg"
        if not asset.is_file():
            raise ApiError(404, "image_not_found", "Снимок наблюдения не найден.")
        return asset

    @staticmethod
    def defect_summary(date_from: datetime | None = None, date_to: datetime | None = None):
        lat, lon = (observations.c.detection[key].as_float() for key in ("lat", "lon"))
        window = {"partition_by": defects.c.id}
        ranked = select(
            defects.c.id, defects.c.class_code, defects.c.synthetic,
            func.count().over(**window).label("observation_count"),
            func.min(trips.c.recorded_at).over(**window).label("first_recorded_at"),
            func.max(trips.c.recorded_at).over(**window).label("last_recorded_at"),
            observations.c.id.label("representative_observation_id"), lat.label("lat"), lon.label("lon"),
            func.row_number().over(**window, order_by=[
                (lat.is_not(None) & lon.is_not(None)).desc(), trips.c.recorded_at.desc(),
                observations.c.best_pts_us.desc(), observations.c.id,
            ]).label("position"),
        ).select_from(defects.join(observations).join(trips, observations.c.trip_id == trips.c.id))
        if date_from is not None:
            ranked = ranked.where(trips.c.recorded_at >= date_from)
        if date_to is not None:
            ranked = ranked.where(trips.c.recorded_at < date_to)
        return ranked.subquery()

    def list_defects(
        self, source: str, class_filter: str | None, status: str | None,
        date_from: datetime | None, date_to: datetime | None,
        bbox: tuple[float, float, float, float] | None, limit: int, offset: int,
    ) -> dict:
        if status not in (None, "confirmed"):
            return {"items": [], "has_more": False}
        summary = self.defect_summary(date_from, date_to)
        query = select(summary).where(summary.c.position == 1)
        if source != "all":
            query = query.where(summary.c.synthetic.is_(source == "test"))
        if class_filter is not None:
            query = query.where(summary.c.class_code == class_filter)
        if bbox is not None:
            west, south, east, north = bbox
            lon = summary.c.lon
            longitude = lon.between(west, east) if west <= east else or_(lon >= west, lon <= east)
            query = query.where(longitude, summary.c.lat.between(south, north))
        with self.engine.connect() as connection:
            rows = connection.execute(query.order_by(summary.c.last_recorded_at.desc(), summary.c.id)
                                      .limit(limit + 1).offset(offset)).mappings().all()
        return {"items": [dict(row) | {"status": "confirmed"} for row in rows[:limit]], "has_more": len(rows) > limit}

    def get_defect(self, defect_id: UUID) -> dict:
        summary = self.defect_summary()
        latest = self.latest_review()
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            defect = connection.execute(select(summary).where(
                summary.c.id == defect_id, summary.c.position == 1,
            )).mappings().one_or_none()
            if defect is None:
                raise ApiError(404, "defect_not_found", "Дефект со связанными наблюдениями не найден.")
            linked = connection.execute(select(
                observations, latest.c.class_code, latest.c.status, trips.c.recorded_at, trips.c.active_run_id,
            ).select_from(
                observations.join(trips, observations.c.trip_id == trips.c.id).outerjoin(latest, true()),
            ).where(observations.c.defect_id == defect_id).order_by(
                trips.c.recorded_at.desc(), observations.c.best_pts_us, observations.c.id,
            )).mappings().all()
        return dict(defect) | {
            "status": "confirmed", "observations": [
                self.describe_observation(row, row, synthetic=defect["synthetic"], active_run_id=row["active_run_id"])
                | {"recorded_at": row["recorded_at"]}
                for row in linked
            ],
        }

    @staticmethod
    def link_defect(connection: Connection, row: RowMapping, class_code: str, status: str, target: UUID | None) -> UUID:
        if status != "confirmed":
            raise ApiError(409, "observation_not_confirmed", "Сначала подтвердите наблюдение.")
        if row["defect_id"] is not None:
            raise ApiError(409, "observation_already_linked", "Сначала отвяжите наблюдение от текущего дефекта.")
        metadata = connection.scalar(select(trips.c.archive_metadata).where(trips.c.id == row["trip_id"]))
        synthetic = metadata.get("synthetic", False)
        if target is None:
            target = uuid4()
            connection.execute(insert(defects).values(id=target, class_code=class_code, synthetic=synthetic))
            return target
        defect = connection.execute(select(defects).where(defects.c.id == target)).mappings().one_or_none()
        if defect is None:
            raise ApiError(404, "defect_not_found", "Дефект не найден.")
        if (defect["class_code"], defect["synthetic"]) != (class_code, synthetic):
            raise ApiError(409, "defect_incompatible", "Для связывания должны совпадать класс и выборка поездки.")
        return target

    def review_observation(
        self, observation_id: UUID, request_id: UUID, action: str, class_code: str | None, comment: str | None,
        requested_defect_id: UUID | None = None,
    ) -> RowMapping:
        with self.engine.begin() as connection:
            # Serialize edits and retries for this observation before reading its current decision.
            row = self.observation_row(connection, observation_id, lock=True)
            query = self.review_query().where(observation_reviews.c.observation_id == observation_id)
            existing = connection.execute(query.where(
                observation_reviews.c.request_id == request_id,
            )).mappings().one_or_none()
            if existing is not None:
                original_class = existing["class_code"] if existing["action"] == "reclassify" else None
                if (existing["action"], original_class, existing["comment"], existing["requested_defect_id"]) != (
                    action, class_code, comment, requested_defect_id,
                ):
                    raise ApiError(409, "review_conflict", "Этот идентификатор уже использован для другого решения.")
                return existing
            latest = connection.execute(query.limit(1)).mappings().one_or_none()
            previous_class = latest["class_code"] if latest else row["detection"]["class_code"]
            previous_status = latest["status"] if latest else row["detection"]["review_status"]
            previous_defect_id = row["defect_id"]
            defect_id = previous_defect_id
            if action == "link":
                defect_id = self.link_defect(connection, row, previous_class, previous_status, requested_defect_id)
            elif action == "unlink":
                if defect_id is None:
                    raise ApiError(409, "observation_not_linked", "Наблюдение ещё не связано с дефектом.")
                defect_id = None
            elif action == "reject" or (class_code is not None and class_code != previous_class):
                defect_id = None
            if defect_id != previous_defect_id:
                connection.execute(update(observations).where(observations.c.id == observation_id).values(defect_id=defect_id))
            return connection.execute(insert(observation_reviews).values(
                observation_id=observation_id, request_id=request_id, action=action,
                previous_class_code=previous_class, class_code=class_code or previous_class,
                previous_status=previous_status, status="rejected" if action == "reject" else "confirmed",
                comment=comment, requested_defect_id=requested_defect_id,
                previous_defect_id=previous_defect_id, defect_id=defect_id,
            ).returning(observation_reviews)).mappings().one()
