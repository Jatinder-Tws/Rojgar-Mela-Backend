"""Add live voice and multi-dimensional evaluation fields to ai_interview_sessions.

Revision ID: k3l4m5n6o7p8
Revises: j2k3l4m5n6o7
Create Date: 2026-11-30 12:10:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from migrations.helpers import add_column_if_missing, drop_column_if_exists

revision: str = "k3l4m5n6o7p8"
down_revision: Union[str, None] = "j2k3l4m5n6o7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("mode", sa.String(length=20), server_default="text", nullable=False),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("evaluation_report", sa.JSON(), nullable=True),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("voice_metrics", sa.JSON(), nullable=True),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("cheat_flags", sa.JSON(), nullable=True),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("started_at", sa.DateTime(), nullable=True),
    )
    add_column_if_missing(
        "ai_interview_sessions",
        sa.Column("completed_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    drop_column_if_exists("ai_interview_sessions", "completed_at")
    drop_column_if_exists("ai_interview_sessions", "started_at")
    drop_column_if_exists("ai_interview_sessions", "cheat_flags")
    drop_column_if_exists("ai_interview_sessions", "voice_metrics")
    drop_column_if_exists("ai_interview_sessions", "evaluation_report")
    drop_column_if_exists("ai_interview_sessions", "duration_seconds")
    drop_column_if_exists("ai_interview_sessions", "mode")
