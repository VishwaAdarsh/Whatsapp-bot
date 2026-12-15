"""Phase 6 schema: agent_paused kill switch and pending_confirmations replay protection.

Revision ID: 0006_phase6_autonomy_and_confirmations
Revises: 0005_phase5_productivity_scheduler
Create Date: 2026-12-15
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_phase6_autonomy_and_confirmations"
down_revision: Union[str, Sequence[str], None] = "0005_phase5_productivity_scheduler"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("productivity_preferences") as batch_op:
        batch_op.add_column(
            sa.Column("agent_paused", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    op.create_table(
        "pending_confirmations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pending_confirmations_user_id", "pending_confirmations", ["user_id"])
    op.create_index("ix_pending_confirmations_session_id", "pending_confirmations", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_pending_confirmations_session_id", table_name="pending_confirmations")
    op.drop_index("ix_pending_confirmations_user_id", table_name="pending_confirmations")
    op.drop_table("pending_confirmations")
    with op.batch_alter_table("productivity_preferences") as batch_op:
        batch_op.drop_column("agent_paused")
