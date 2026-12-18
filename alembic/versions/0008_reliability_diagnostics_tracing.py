"""Add trace_id, processing_stage, decision metadata, and reply event linkage.

Revision ID: 0008_reliability_diagnostics_tracing
Revises: 0007_contact_auto_reply_toggle
Create Date: 2026-12-19
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_reliability_diagnostics_tracing"
down_revision: Union[str, Sequence[str], None] = "0007_contact_auto_reply_toggle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("processed_events") as batch_op:
        batch_op.add_column(sa.Column("trace_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("processing_stage", sa.String(length=48), nullable=True))
        batch_op.add_column(sa.Column("decision_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("decision_reason_code", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_processed_events_trace_id", ["trace_id"])

    with op.batch_alter_table("reply_instructions") as batch_op:
        batch_op.add_column(sa.Column("trace_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("event_id", sa.String(length=128), nullable=True))
        batch_op.create_index("ix_reply_instructions_trace_id", ["trace_id"])
        batch_op.create_index("ix_reply_instructions_event_id", ["event_id"])


def downgrade() -> None:
    with op.batch_alter_table("reply_instructions") as batch_op:
        batch_op.drop_index("ix_reply_instructions_event_id")
        batch_op.drop_index("ix_reply_instructions_trace_id")
        batch_op.drop_column("event_id")
        batch_op.drop_column("trace_id")

    with op.batch_alter_table("processed_events") as batch_op:
        batch_op.drop_index("ix_processed_events_trace_id")
        batch_op.drop_column("updated_at")
        batch_op.drop_column("decision_reason_code")
        batch_op.drop_column("decision_status")
        batch_op.drop_column("processing_stage")
        batch_op.drop_column("trace_id")
