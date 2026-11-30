"""activity.exclude_power/exclude_hr/exclude_speed: per-activity outlier exclusions.

Lets the user exclude a corrupted power, heart-rate or GPS/speed stream from curves,
records, zones and training load without modifying the raw FIT samples.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29 19:15:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "activity",
        sa.Column(
            "exclude_power",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="Exclude power from curves, records, zones and power training load",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "exclude_hr",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="Exclude heart rate from curves, records, zones and HR training load",
        ),
        schema="garmin",
    )
    op.add_column(
        "activity",
        sa.Column(
            "exclude_speed",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="Exclude speed and distance stream from curves and distance records",
        ),
        schema="garmin",
    )


def downgrade() -> None:
    op.drop_column("activity", "exclude_speed", schema="garmin")
    op.drop_column("activity", "exclude_hr", schema="garmin")
    op.drop_column("activity", "exclude_power", schema="garmin")
