"""add usernames and owner role

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-03
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("username", sa.String(length=64), nullable=True))

    # Backfill from the email local part, then make collisions unique.
    op.execute(
        """
        UPDATE users
        SET username = left(
            regexp_replace(lower(split_part(email, '@', 1)), '[^a-z0-9_.-]', '', 'g'),
            50
        )
        """
    )
    op.execute(
        """
        UPDATE users
        SET username = 'user_' || substr(id, 5, 10)
        WHERE username IS NULL OR username = ''
        """
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT id,
                   username,
                   row_number() OVER (PARTITION BY username ORDER BY created_at, id) AS rn
            FROM users
        )
        UPDATE users AS u
        SET username = left(r.username, 50) || '_' || r.rn
        FROM ranked AS r
        WHERE u.id = r.id AND r.rn > 1
        """
    )

    op.alter_column("users", "username", nullable=False)
    op.create_unique_constraint("users_username_key", "users", ["username"])

    op.drop_constraint("role_values", "users", type_="check")
    op.create_check_constraint(
        "role_values", "users", "role IN ('owner', 'admin', 'user')"
    )


def downgrade() -> None:
    op.drop_constraint("role_values", "users", type_="check")
    op.create_check_constraint("role_values", "users", "role IN ('admin', 'user')")
    op.drop_constraint("users_username_key", "users", type_="unique")
    op.drop_column("users", "username")
