"""Add strava_workout_type (race tag) column to garmin.activity.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-06 09:40:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "activity",
        sa.Column(
            "strava_workout_type",
            sa.SmallInteger(),
            nullable=True,
            comment="Strava workout_type (11 = cycling race, 1 = running race)",
        ),
        schema="garmin",
    )


def downgrade() -> None:
    op.drop_column("activity", "strava_workout_type", schema="garmin")
