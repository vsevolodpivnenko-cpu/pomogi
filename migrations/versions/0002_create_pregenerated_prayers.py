"""Создание таблицы предварительно сгенерированных молитв.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "pregenerated_prayers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "event_id",
            sa.Integer,
            sa.ForeignKey("disaster_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("event_id", name="uq_pregenerated_prayer_event_id"),
    )
    op.create_index("ix_pregenerated_prayers_event_id", "pregenerated_prayers", ["event_id"])


def downgrade() -> None:
    op.drop_table("pregenerated_prayers")
