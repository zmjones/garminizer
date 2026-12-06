"""Add garmin.training_note for qualitative cycling, race, and lifting notes.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-06 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_note",
        sa.Column("note_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("activity_id", sa.BigInteger(), nullable=True),
        sa.Column("category", sa.Text(), nullable=False, server_default="cycling"),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "category IN ('cycling', 'lifting', 'general')",
            name=op.f("ck_training_note_category"),
        ),
        sa.ForeignKeyConstraint(
            ["activity_id"],
            ["garmin.activity.activity_id"],
            name=op.f("fk_training_note_activity_id_activity"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("note_id", name=op.f("pk_training_note")),
        schema="garmin",
        comment="Qualitative training, race, and lifting notes, optionally linked to an activity.",
    )
    op.create_index(op.f("ix_training_note_day"), "training_note", ["day"], schema="garmin")
    op.create_index(
        op.f("ix_training_note_activity_id"), "training_note", ["activity_id"], schema="garmin"
    )
    op.create_index(
        "ix_training_note_day_category", "training_note", ["day", "category"], schema="garmin"
    )


def downgrade() -> None:
    op.drop_index("ix_training_note_day_category", table_name="training_note", schema="garmin")
    op.drop_index(op.f("ix_training_note_activity_id"), table_name="training_note", schema="garmin")
    op.drop_index(op.f("ix_training_note_day"), table_name="training_note", schema="garmin")
    op.drop_table("training_note", schema="garmin")
