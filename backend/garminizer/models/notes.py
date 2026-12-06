"""User-authored training, race, and lifting notes (optionally linked to an activity)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from garminizer.db.base import Base, Big, Day

NOTE_CATEGORIES = ("cycling", "lifting", "general")


class TrainingNote(Base):
    __tablename__ = "training_note"
    __table_args__ = (
        CheckConstraint(
            f"category IN ({', '.join(repr(v) for v in NOTE_CATEGORIES)})",
            name="category",
        ),
        Index("ix_training_note_day_category", "day", "category"),
        {
            "comment": (
                "Qualitative training, race, and lifting notes, optionally linked to an activity."
            )
        },
    )

    note_id: Mapped[Big] = mapped_column(
        primary_key=True, autoincrement=True, comment="Note ID (generated)"
    )
    day: Mapped[Day] = mapped_column(index=True, comment="Athlete's local calendar date")
    activity_id: Mapped[Big | None] = mapped_column(
        ForeignKey("activity.activity_id", ondelete="SET NULL"),
        index=True,
        comment="Linked Garmin activity, if any",
    )
    category: Mapped[str] = mapped_column(default="cycling", comment="cycling | lifting | general")
    title: Mapped[str | None] = mapped_column(
        comment="Short heading, e.g. 'tnr', '4 x 5 @ 313', '345 backsquat'"
    )
    body: Mapped[str] = mapped_column(comment="Full free-text / markdown note")
    created_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), comment="When the note was created"
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), comment="Last update timestamp"
    )
