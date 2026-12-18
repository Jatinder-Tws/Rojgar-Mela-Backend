"""Add is_internship flag to industrial_visits.

Revision ID: l4m5n6o7p8q9
Revises: k3l4m5n6o7p8
Create Date: 2026-12-18 11:45:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from migrations.helpers import add_column_if_missing, drop_column_if_exists

revision: str = "l4m5n6o7p8q9"
down_revision: Union[str, None] = "k3l4m5n6o7p8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_column_if_missing(
        "industrial_visits",
        sa.Column(
            "is_internship",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    drop_column_if_exists("industrial_visits", "is_internship")
