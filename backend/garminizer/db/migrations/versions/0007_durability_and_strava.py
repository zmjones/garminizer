"""activity durability splits (after 1500/2000 kJ) and Strava linking columns.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-29 20:32:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "activity",
        sa.Column(
            "best_300s_after_1500kj_w",
            sa.REAL(),
            nullable=True,
            comment="Best 5-min power (W) after burning 1500 kJ in this activity",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "best_1200s_after_1500kj_w",
            sa.REAL(),
            nullable=True,
            comment="Best 20-min power (W) after burning 1500 kJ in this activity",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "best_300s_after_2000kj_w",
            sa.REAL(),
            nullable=True,
            comment="Best 5-min power (W) after burning 2000 kJ in this activity",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "best_1200s_after_2000kj_w",
            sa.REAL(),
            nullable=True,
            comment="Best 20-min power (W) after burning 2000 kJ in this activity",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "strava_id",
            sa.BigInteger(),
            nullable=True,
            comment="Matched Strava activity ID for external linking",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "strava_name",
            sa.Text(),
            nullable=True,
            comment="Matched Strava activity title",
        ),
        schema="garmin",
    )


def downgrade() -> None:
    op.drop_column("activity", "strava_name", schema="garmin")
    op.drop_column("activity", "strava_id", schema="garmin")
    op.drop_column("activity", "best_1200s_after_2000kj_w", schema="garmin")
    op.drop_column("activity", "best_300s_after_2000kj_w", schema="garmin")
    op.drop_column("activity", "best_1200s_after_1500kj_w", schema="garmin")
    op.drop_column("activity", "best_300s_after_1500kj_w", schema="garmin")
