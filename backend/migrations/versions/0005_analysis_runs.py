"""Preserve previous observations when a trip is processed again."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requested_model_sha256", sa.String(64)),
        sa.Column("model_sha256", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(40)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name="valid_analysis_run_status"),
    )
    op.create_index("analysis_runs_trip_created", "analysis_runs", ["trip_id", "created_at"])
    op.add_column("trips", sa.Column("active_run_id", sa.Uuid(), sa.ForeignKey("analysis_runs.id", name="trips_active_run_fk")))
    op.add_column("processing_jobs", sa.Column("run_id", sa.Uuid(), sa.ForeignKey("analysis_runs.id")))
    op.add_column("observations", sa.Column("run_id", sa.Uuid(), sa.ForeignKey("analysis_runs.id")))


def downgrade() -> None:
    op.drop_column("observations", "run_id")
    op.drop_column("processing_jobs", "run_id")
    op.drop_column("trips", "active_run_id")
    op.drop_table("analysis_runs")
