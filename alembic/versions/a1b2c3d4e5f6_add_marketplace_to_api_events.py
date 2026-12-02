"""add marketplace to api events

Revision ID: a1b2c3d4e5f6
Revises: 9c2d3e4f5a61
Create Date: 2026-12-02

"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "a1b2c3d4e5f6"
down_revision = "9c2d3e4f5a61"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_events", sa.Column("marketplace", sa.String(length=16), nullable=True))
    op.create_index("ix_api_events_marketplace", "api_events", ["marketplace"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_api_events_marketplace", table_name="api_events")
    op.drop_column("api_events", "marketplace")
