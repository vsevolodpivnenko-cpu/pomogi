"""Начальная схема.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "disaster_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("event_type", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("country", sa.String(80)),
        sa.Column("city", sa.String(80)),
        sa.Column("event_date", sa.Date),
        sa.Column("summary", sa.Text),
        sa.Column("published_at", TS, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("rescue_confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("rescue_quote", sa.Text),
        sa.Column("primary_source_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("primary_source_url", sa.String(1000), nullable=False, server_default=""),
    )
    op.create_index("ix_event_published", "disaster_events", ["published_at"])

    op.create_table(
        "news_articles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("source_key", sa.String(100), nullable=False),
        sa.Column("source_name", sa.String(200), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column("guid", sa.String(1000), nullable=False),
        sa.Column("title", sa.String(400), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("published_at", TS, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="new"),
        sa.Column("note", sa.String(400)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="SET NULL")),
        sa.UniqueConstraint("url", name="uq_article_url"),
        sa.UniqueConstraint("source_key", "guid", name="uq_article_source_guid"),
    )
    op.create_index("ix_article_status_published", "news_articles", ["status", "published_at"])
    op.create_index("ix_article_fingerprint", "news_articles", ["fingerprint"])

    op.create_table(
        "event_sources",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("article_id", sa.Integer, sa.ForeignKey("news_articles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_key", sa.String(100), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.UniqueConstraint("event_id", "article_id", name="uq_event_article"),
    )
    op.create_index("ix_event_sources_event_id", "event_sources", ["event_id"])

    op.create_table(
        "event_facts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("article_id", sa.Integer, sa.ForeignKey("news_articles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("metric", sa.String(10), nullable=False),
        sa.Column("value", sa.Integer, nullable=False),
        sa.Column("quote", sa.Text, nullable=False),
        sa.Column("source_key", sa.String(100), nullable=False),
        sa.Column("source_url", sa.String(1000), nullable=False),
        sa.Column("published_at", TS, nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="verified"),
        sa.UniqueConstraint("event_id", "article_id", "metric", name="uq_fact_event_article_metric"),
    )
    op.create_index("ix_event_facts_event_id", "event_facts", ["event_id"])

    op.create_table(
        "fact_history",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("metric", sa.String(10), nullable=False),
        sa.Column("old_value", sa.Integer),
        sa.Column("new_value", sa.Integer, nullable=False),
        sa.Column("source_key", sa.String(100), nullable=False),
        sa.Column("source_url", sa.String(1000), nullable=False),
        sa.Column("changed_at", TS, nullable=False),
    )
    op.create_index("ix_fact_history_event_id", "fact_history", ["event_id"])

    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("telegram_id", sa.BigInteger, nullable=False, unique=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("last_seen", TS, nullable=False),
        sa.Column("blocked", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "user_event_history",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shown_at", TS, nullable=False),
        sa.UniqueConstraint("user_id", "event_id", name="uq_user_event"),
    )
    op.create_index("ix_user_event_history_user_id", "user_event_history", ["user_id"])

    op.create_table(
        "generated_prayers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.Integer, sa.ForeignKey("disaster_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("user_id", "event_id", name="uq_prayer_user_event"),
    )
    op.create_index("ix_generated_prayers_user_id", "generated_prayers", ["user_id"])

    op.create_table(
        "processing_jobs",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("locked_until", TS, nullable=False),
        sa.Column("detail", sa.String(400)),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_table(
        "provider_usage",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("requests", sa.Integer, nullable=False, server_default="0"),
        sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("provider", "day", name="uq_usage_provider_day"),
    )
    op.create_table(
        "source_health",
        sa.Column("url", sa.String(1000), primary_key=True),
        sa.Column("consecutive_failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("last_error", sa.String(300)),
    )


def downgrade() -> None:
    for t in (
        "source_health", "provider_usage", "processing_jobs", "generated_prayers", "user_event_history",
        "users", "fact_history", "event_facts", "event_sources", "news_articles", "disaster_events",
    ):  # fmt: skip
        op.drop_table(t)
