"""Register APK installations and scope their upload sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "upload_devices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("invite_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key_hash", sa.String(64)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.add_column("upload_sessions", sa.Column("device_id", sa.Uuid()))
    op.create_foreign_key("upload_session_device_fk", "upload_sessions", "upload_devices", ["device_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint("upload_session_device_fk", "upload_sessions", type_="foreignkey")
    op.drop_column("upload_sessions", "device_id")
    op.drop_table("upload_devices")
