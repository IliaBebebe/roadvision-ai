"""Store separate defect identities and observation linkage history."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "defects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("class_code", sa.String(3), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("class_code IN ('D00', 'D10', 'D20', 'D40')", name="defects_valid_class"),
    )
    op.add_column("observations", sa.Column("defect_id", sa.Uuid(), sa.ForeignKey("defects.id")))
    op.create_index("observations_defect_id", "observations", ["defect_id"])
    op.add_column("observation_reviews", sa.Column("requested_defect_id", sa.Uuid()))
    op.add_column("observation_reviews", sa.Column("previous_defect_id", sa.Uuid(), sa.ForeignKey("defects.id")))
    op.add_column("observation_reviews", sa.Column("defect_id", sa.Uuid(), sa.ForeignKey("defects.id")))


def downgrade() -> None:
    op.drop_column("observation_reviews", "defect_id")
    op.drop_column("observation_reviews", "previous_defect_id")
    op.drop_column("observation_reviews", "requested_defect_id")
    op.drop_index("observations_defect_id", table_name="observations")
    op.drop_column("observations", "defect_id")
    op.drop_table("defects")
