"""Keep an append-only history of observation decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "observation_reviews",
        sa.Column("sequence", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("observation_id", sa.Uuid(), sa.ForeignKey("observations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("previous_class_code", sa.String(3), nullable=False),
        sa.Column("class_code", sa.String(3), nullable=False),
        sa.Column("previous_status", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("comment", sa.String(1000)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.UniqueConstraint("observation_id", "request_id", name="observation_reviews_request"),
    )
    op.create_index("observation_reviews_order", "observation_reviews", ["observation_id", "sequence"])


def downgrade() -> None:
    op.drop_table("observation_reviews")
