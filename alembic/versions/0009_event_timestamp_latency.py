"""Add event_timestamp_utc to processed_events for delivery latency diagnostics.

Revision ID: 0009_event_timestamp_latency
Revises: 0008_reliability_diagnostics_tracing
Create Date: 2026-12-19
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009_event_timestamp_latency"
down_revision: Union[str, Sequence[str], None] = "0008_reliability_diagnostics_tracing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("processed_events") as batch_op:
        batch_op.add_column(sa.Column("event_timestamp_utc", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("processed_events") as batch_op:
        batch_op.drop_column("event_timestamp_utc")
