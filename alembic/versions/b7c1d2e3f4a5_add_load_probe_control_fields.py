"""add load probe runner and stop controls

Revision ID: b7c1d2e3f4a5
Revises: a1b2c3d4e5f6
Create Date: 2026-12-03
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7c1d2e3f4a5"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("load_probe_runs", sa.Column("runner", sa.String(length=16), nullable=True))
    op.add_column(
        "load_probe_runs",
        sa.Column(
            "stop_requested",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "load_probe_runs",
        sa.Column("requested_by", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_load_probe_runs_status_runner",
        "load_probe_runs",
        ["status", "runner"],
    )


def downgrade() -> None:
    op.drop_index("ix_load_probe_runs_status_runner", table_name="load_probe_runs")
    op.drop_column("load_probe_runs", "requested_by")
    op.drop_column("load_probe_runs", "stop_requested")
    op.drop_column("load_probe_runs", "runner")
