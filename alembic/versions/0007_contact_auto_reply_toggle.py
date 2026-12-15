"""Phase 6b schema: add auto_reply_enabled flag to contacts for selective auto-reply.

Revision ID: 0007_contact_auto_reply_toggle
Revises: 0006_phase6_autonomy_and_confirmations
Create Date: 2026-12-15
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_contact_auto_reply_toggle"
down_revision: Union[str, Sequence[str], None] = "0006_phase6_autonomy_and_confirmations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("contacts") as batch_op:
        batch_op.add_column(
            sa.Column("auto_reply_enabled", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    with op.batch_alter_table("contacts") as batch_op:
        batch_op.drop_column("auto_reply_enabled")
