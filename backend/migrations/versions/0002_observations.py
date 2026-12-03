"""Store observations and detection leases."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("processing_jobs", sa.Column("lease_id", sa.Uuid()))
    op.add_column("processing_jobs", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.create_table(
        "observations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
        sa.Column("best_pts_us", sa.BigInteger(), nullable=False),
        sa.Column("detection", JSONB(), nullable=False),
    )
    op.create_index("observations_trip_pts", "observations", ["trip_id", "best_pts_us"])


def downgrade() -> None:
    op.drop_table("observations")
    op.drop_column("processing_jobs", "lease_until")
    op.drop_column("processing_jobs", "lease_id")
