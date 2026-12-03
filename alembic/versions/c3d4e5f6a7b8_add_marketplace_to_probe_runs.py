"""add marketplace and product pools to probe runs

Revision ID: c3d4e5f6a7b8
Revises: b7c1d2e3f4a5
Create Date: 2026-12-03
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b7c1d2e3f4a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "load_probe_runs", sa.Column("marketplace", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "load_probe_runs", sa.Column("urls", postgresql.JSONB(), nullable=True)
    )
    op.add_column(
        "load_probe_runs",
        sa.Column("by_marketplace", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "load_probe_attempts",
        sa.Column("marketplace", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "block_probe_runs",
        sa.Column("marketplace", sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("block_probe_runs", "marketplace")
    op.drop_column("load_probe_attempts", "marketplace")
    op.drop_column("load_probe_runs", "by_marketplace")
    op.drop_column("load_probe_runs", "urls")
    op.drop_column("load_probe_runs", "marketplace")
