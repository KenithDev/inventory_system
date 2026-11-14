"""Amplía la precisión de indicadores_semanales.ei a Numeric(12, 8).

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-26
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "indicadores_semanales",
        "ei",
        existing_type=sa.Numeric(precision=10, scale=4),
        type_=sa.Numeric(precision=12, scale=8),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "indicadores_semanales",
        "ei",
        existing_type=sa.Numeric(precision=12, scale=8),
        type_=sa.Numeric(precision=10, scale=4),
        existing_nullable=True,
    )
