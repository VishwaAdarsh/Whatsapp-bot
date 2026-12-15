"""Phase 4 schema: voice_jobs table for voice ingestion & STT lifecycle tracking.

Revision ID: 0004_phase4_voice_jobs
Revises: 0003_phase3_intelligence_and_memory
Create Date: 2026-12-15
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_phase4_voice_jobs"
down_revision: Union[str, Sequence[str], None] = "0003_phase3_intelligence_and_memory"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "voice_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=True),
        sa.Column("idempotency_key", sa.String(length=192), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("transcript_text", sa.Text(), nullable=True),
        sa.Column("detected_language", sa.String(length=32), nullable=True),
        sa.Column("transcript_confidence", sa.Float(), nullable=True),
        sa.Column("is_uncertain", sa.Boolean(), nullable=False),
        sa.Column("tts_generated", sa.Boolean(), nullable=False),
        sa.Column("error_detail", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index("ix_voice_jobs_device_id", "voice_jobs", ["device_id"])
    op.create_index("ix_voice_jobs_user_id", "voice_jobs", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_voice_jobs_user_id", table_name="voice_jobs")
    op.drop_index("ix_voice_jobs_device_id", table_name="voice_jobs")
    op.drop_table("voice_jobs")
