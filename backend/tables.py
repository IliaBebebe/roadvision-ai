from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, Double, ForeignKey,
    Identity, Index, Integer, MetaData, String, Table, UniqueConstraint, Uuid, func,
)
from sqlalchemy.dialects.postgresql import JSONB


metadata = MetaData()

upload_devices = Table(
    "upload_devices", metadata,
    Column("id", Uuid, primary_key=True),
    Column("invite_hash", String(64), nullable=False, unique=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("key_hash", String(64)),
    Column("revoked_at", DateTime(timezone=True)),
)

upload_sessions = Table(
    "upload_sessions", metadata,
    Column("id", Uuid, primary_key=True),
    Column("trip_id", Uuid, nullable=False, unique=True),
    Column("device_id", ForeignKey("upload_devices.id")),
    Column("total_size", BigInteger, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("chunk_size_bytes", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('RECEIVING', 'ACCEPTED')", name="valid_upload_status"),
)

upload_chunks = Table(
    "upload_chunks", metadata,
    Column("upload_id", ForeignKey("upload_sessions.id", ondelete="CASCADE"), primary_key=True),
    Column("index", Integer, primary_key=True),
    Column("size_bytes", Integer, nullable=False),
    Column("sha256", String(64), nullable=False),
)

trips = Table(
    "trips", metadata,
    Column("id", Uuid, primary_key=True),
    Column("archive_path", String(100), nullable=False, unique=True),
    Column("archive_sha256", String(64), nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("archive_metadata", JSONB, nullable=False),
    Column("active_run_id", ForeignKey("analysis_runs.id", use_alter=True, name="trips_active_run_fk")),
    Index("trips_recorded_at_id", "recorded_at", "id"),
)

analysis_runs = Table(
    "analysis_runs", metadata,
    Column("id", Uuid, primary_key=True),
    Column("trip_id", ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
    Column("requested_model_sha256", String(64)),
    Column("model_sha256", String(64)),
    Column("status", String(16), nullable=False),
    Column("error_code", String(40)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name="valid_analysis_run_status"),
    Index("analysis_runs_trip_created", "trip_id", "created_at"),
)

gps_points = Table(
    "gps_points", metadata,
    Column("trip_id", ForeignKey("trips.id", ondelete="CASCADE"), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("utc_time_ms", BigInteger, nullable=False),
    Column("elapsed_realtime_ns", BigInteger, nullable=False),
    Column("lat", Double, nullable=False),
    Column("lon", Double, nullable=False),
    Column("horizontal_accuracy_m", Double, nullable=False),
    Column("altitude_m", Double),
    Column("speed_mps", Double),
    Column("bearing_deg", Double),
    Column("provider", String(100)),
    Column("mock", Boolean),
    Index("gps_points_trip_time", "trip_id", "elapsed_realtime_ns"),
)

processing_jobs = Table(
    "processing_jobs", metadata,
    Column("id", Uuid, primary_key=True),
    Column("trip_id", ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("run_id", ForeignKey("analysis_runs.id")),
    Column("status", String(16), nullable=False),
    Column("stage", String(32), nullable=False),
    Column("progress", Integer, nullable=False, server_default="0"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("error_code", String(40)),
    Column("lease_id", Uuid),
    Column("lease_until", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name="valid_job_status"),
    CheckConstraint("progress BETWEEN 0 AND 100", name="valid_job_progress"),
    Index("processing_jobs_queue", "status", "stage", "created_at"),
)

defects = Table(
    "defects", metadata,
    Column("id", Uuid, primary_key=True),
    Column("class_code", String(3), nullable=False),
    Column("synthetic", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("class_code IN ('D00', 'D10', 'D20', 'D40')", name="defects_valid_class"),
)

observations = Table(
    "observations", metadata,
    Column("id", Uuid, primary_key=True),
    Column("trip_id", ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
    Column("run_id", ForeignKey("analysis_runs.id")),
    Column("best_pts_us", BigInteger, nullable=False),
    Column("detection", JSONB, nullable=False),
    Column("defect_id", ForeignKey("defects.id")),
    Index("observations_trip_pts", "trip_id", "best_pts_us"),
    Index("observations_defect_id", "defect_id"),
)

observation_reviews = Table(
    "observation_reviews", metadata,
    Column("sequence", BigInteger, Identity(), primary_key=True),
    Column("observation_id", ForeignKey("observations.id", ondelete="CASCADE"), nullable=False),
    Column("request_id", Uuid, nullable=False),
    Column("action", String(16), nullable=False),
    Column("previous_class_code", String(3), nullable=False),
    Column("class_code", String(3), nullable=False),
    Column("previous_status", String(24), nullable=False),
    Column("status", String(24), nullable=False),
    Column("requested_defect_id", Uuid),
    Column("previous_defect_id", ForeignKey("defects.id")),
    Column("defect_id", ForeignKey("defects.id")),
    Column("comment", String(1000)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()),
    UniqueConstraint("observation_id", "request_id", name="observation_reviews_request"),
    Index("observation_reviews_order", "observation_id", "sequence"),
)

trip_deletions = Table(
    "trip_deletions", metadata,
    Column("trip_id", Uuid, primary_key=True),
    Column("observation_ids", JSONB, nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("removed_at", DateTime(timezone=True)),
)
