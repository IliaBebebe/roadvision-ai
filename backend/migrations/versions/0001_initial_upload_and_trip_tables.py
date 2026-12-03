"""initial upload and trip tables

Revision ID: 0001
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.create_table(
        "trips",
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('archive_path', sa.String(length=100), nullable=False),
        sa.Column('archive_sha256', sa.String(length=64), nullable=False),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('archive_metadata', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('archive_path'),
    )
    op.create_index('trips_recorded_at_id', 'trips', ['recorded_at', 'id'], unique=False)
    op.create_table(
        "upload_sessions",
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('trip_id', sa.Uuid(), nullable=False),
        sa.Column('total_size', sa.BigInteger(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('chunk_size_bytes', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("status IN ('RECEIVING', 'ACCEPTED')", name='valid_upload_status'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('trip_id'),
    )
    op.create_table(
        "gps_points",
        sa.Column('trip_id', sa.Uuid(), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('utc_time_ms', sa.BigInteger(), nullable=False),
        sa.Column('elapsed_realtime_ns', sa.BigInteger(), nullable=False),
        sa.Column('lat', sa.Double(), nullable=False),
        sa.Column('lon', sa.Double(), nullable=False),
        sa.Column('horizontal_accuracy_m', sa.Double(), nullable=False),
        sa.Column('altitude_m', sa.Double(), nullable=True),
        sa.Column('speed_mps', sa.Double(), nullable=True),
        sa.Column('bearing_deg', sa.Double(), nullable=True),
        sa.Column('provider', sa.String(length=100), nullable=True),
        sa.Column('mock', sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('trip_id', 'sequence'),
    )
    op.create_index('gps_points_trip_time', 'gps_points', ['trip_id', 'elapsed_realtime_ns'], unique=False)
    op.create_table(
        "processing_jobs",
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('trip_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('stage', sa.String(length=32), nullable=False),
        sa.Column('progress', sa.Integer(), server_default='0', nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('error_code', sa.String(length=40), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name='valid_job_status'),
        sa.CheckConstraint('progress BETWEEN 0 AND 100', name='valid_job_progress'),
        sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('trip_id'),
    )
    op.create_index('processing_jobs_queue', 'processing_jobs', ['status', 'stage', 'created_at'], unique=False)
    op.create_table(
        "upload_chunks",
        sa.Column('upload_id', sa.Uuid(), nullable=False),
        sa.Column('index', sa.Integer(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(['upload_id'], ['upload_sessions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('upload_id', 'index'),
    )


def downgrade() -> None:
    op.drop_table('upload_chunks')
    op.drop_index('processing_jobs_queue', table_name='processing_jobs')
    op.drop_table('processing_jobs')
    op.drop_index('gps_points_trip_time', table_name='gps_points')
    op.drop_table('gps_points')
    op.drop_table('upload_sessions')
    op.drop_index('trips_recorded_at_id', table_name='trips')
    op.drop_table('trips')
