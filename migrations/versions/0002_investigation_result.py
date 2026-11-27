"""Investigations keep the full agent result and who started them.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("result", postgresql.JSONB(), nullable=True))
    op.add_column(
        "investigations",
        sa.Column("started_by", sa.String(200), server_default="system", nullable=False),
    )
    op.create_index(
        "ix_investigations_alert_created", "investigations", ["alert_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_investigations_alert_created", table_name="investigations")
    op.drop_column("investigations", "started_by")
    op.drop_column("investigations", "result")
