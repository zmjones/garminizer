"""Training, race, and lifting notes API (activity-linked and standalone)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from garminizer import models as m
from garminizer.api.deps import SessionDep, rows
from garminizer.api.schemas import Model

router = APIRouter(prefix="/api/notes", tags=["notes"])

NoteCategory = Literal["cycling", "lifting", "general"]


class TrainingNoteOut(Model):
    note_id: int
    day: date
    activity_id: int | None = None
    activity_name: str | None = None
    category: NoteCategory
    title: str | None = None
    body: str
    created_at: datetime
    updated_at: datetime


class TrainingNoteIn(Model):
    day: date
    activity_id: int | None = None
    category: NoteCategory = "cycling"
    title: str | None = None
    body: str


class TrainingNotePatch(Model):
    day: date | None = None
    activity_id: int | None = None
    category: NoteCategory | None = None
    title: str | None = None
    body: str | None = None


class BulkNoteImportIn(Model):
    notes: list[TrainingNoteIn]
    auto_match: bool = True


class BulkNoteImportOut(Model):
    inserted: int
    updated: int
    matched_activities: int


def _match_activity(session: SessionDep, day: date, category: str, title: str | None) -> int | None:
    """Find the best matching activity on ``day`` (or ``day - 1`` for post-race TNR notes)."""
    if category == "general":
        return None
    sport_group = "ride" if category == "cycling" else "strength"
    cands = rows(
        session,
        """
        SELECT activity_id, start_time_local::date AS d,
               COALESCE(strava_name, name, '') AS name,
               COALESCE(duration_s, 0) AS dur,
               COALESCE(strava_workout_type, 0) AS wt
        FROM garmin.activity
        WHERE start_time_local::date BETWEEN :d0 AND :d1
          AND sport_group = :sport_group
        ORDER BY (start_time_local::date = :day) DESC,
                 (COALESCE(strava_workout_type, 0) = 11) DESC,
                 dur DESC
        """,
        d0=day - timedelta(days=1),
        d1=day,
        day=day,
        sport_group=sport_group,
    )
    if not cands:
        return None
    same_day = [c for c in cands if c["d"] == day]
    title_l = (title or "").lower()
    if same_day:
        if title_l:
            for c in same_day:
                if title_l in str(c["name"]).lower() or (
                    "tnr" in title_l and "tnr" in str(c["name"]).lower()
                ):
                    return int(c["activity_id"])
        return int(same_day[0]["activity_id"])
    # For cycling race notes written the morning after (e.g. Wed note for Tue TNR), match day-1
    if category == "cycling" and any(k in title_l for k in ("tnr", "keirin", "kierin", "race")):
        for c in cands:
            nm = str(c["name"]).lower()
            if c["wt"] == 11 or any(k in nm for k in ("tnr", "keirin", "kierin", "track")):
                return int(c["activity_id"])
    return None


@router.get("", response_model=list[TrainingNoteOut])
def list_notes(
    session: SessionDep,
    start: Annotated[date | None, Query()] = None,
    end: Annotated[date | None, Query()] = None,
    category: Annotated[NoteCategory | None, Query()] = None,
    activity_id: Annotated[int | None, Query()] = None,
    include_same_day: Annotated[bool, Query()] = False,
    q: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[TrainingNoteOut]:
    """List training notes, optionally filtered by date range, category, activity, or keyword."""
    q_like = f"%{q.strip()}%" if q and q.strip() else None
    sql = """
        SELECT n.note_id, n.day, n.activity_id,
               COALESCE(a.strava_name, a.name) AS activity_name,
               n.category, n.title, n.body, n.created_at, n.updated_at
        FROM garmin.training_note n
        LEFT JOIN garmin.activity a ON a.activity_id = n.activity_id
        WHERE (CAST(:aid AS bigint) IS NULL OR n.activity_id = CAST(:aid AS bigint) OR (
                :same_day AND n.day = (
                    SELECT start_time_local::date FROM garmin.activity
                    WHERE activity_id = CAST(:aid AS bigint)
                )
              ))
          AND (CAST(:start AS date) IS NULL OR n.day >= CAST(:start AS date))
          AND (CAST(:end AS date) IS NULL OR n.day <= CAST(:end AS date))
          AND (CAST(:cat AS text) IS NULL OR n.category = CAST(:cat AS text))
          AND (CAST(:q AS text) IS NULL OR COALESCE(n.title, '') ILIKE CAST(:q AS text)
               OR n.body ILIKE CAST(:q AS text))
        ORDER BY n.day DESC, n.note_id DESC
        LIMIT :limit
    """
    return [
        TrainingNoteOut(**r)
        for r in rows(
            session,
            sql,
            aid=activity_id,
            same_day=include_same_day,
            start=start,
            end=end,
            cat=category,
            q=q_like,
            limit=limit,
        )
    ]


@router.post("", response_model=TrainingNoteOut, status_code=201)
def create_note(body: TrainingNoteIn, session: SessionDep) -> TrainingNoteOut:
    """Create a training note, optionally linked to an activity."""
    note = m.TrainingNote(
        day=body.day,
        activity_id=body.activity_id,
        category=body.category,
        title=body.title.strip() if body.title else None,
        body=body.body.strip(),
    )
    session.add(note)
    session.commit()
    session.refresh(note)
    act_name: str | None = None
    if note.activity_id is not None:
        act = session.get(m.Activity, note.activity_id)
        if act is not None:
            act_name = act.strava_name or act.name
    return TrainingNoteOut(
        note_id=note.note_id,
        day=note.day,
        activity_id=note.activity_id,
        activity_name=act_name,
        category=note.category,
        title=note.title,
        body=note.body,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


@router.patch("/{note_id}", response_model=TrainingNoteOut)
def update_note(note_id: int, body: TrainingNotePatch, session: SessionDep) -> TrainingNoteOut:
    """Update an existing training note."""
    note = session.get(m.TrainingNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="note not found")
    if body.day is not None:
        note.day = body.day
    if body.activity_id is not None:
        note.activity_id = body.activity_id
    if body.category is not None:
        note.category = body.category
    if body.title is not None:
        note.title = body.title.strip() or None
    if body.body is not None:
        note.body = body.body.strip()
    note.updated_at = datetime.now(UTC)
    session.commit()
    session.refresh(note)
    act_name: str | None = None
    if note.activity_id is not None:
        act = session.get(m.Activity, note.activity_id)
        if act is not None:
            act_name = act.strava_name or act.name
    return TrainingNoteOut(
        note_id=note.note_id,
        day=note.day,
        activity_id=note.activity_id,
        activity_name=act_name,
        category=note.category,
        title=note.title,
        body=note.body,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


@router.delete("/{note_id}", status_code=204)
def delete_note(note_id: int, session: SessionDep) -> None:
    """Delete a training note."""
    note = session.get(m.TrainingNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="note not found")
    session.delete(note)
    session.commit()


@router.post("/import", response_model=BulkNoteImportOut)
def import_notes(payload: BulkNoteImportIn, session: SessionDep) -> BulkNoteImportOut:
    """Bulk-upsert training notes and optionally auto-link them to activities on the same day."""
    inserted = 0
    updated = 0
    matched = 0
    for item in payload.notes:
        title = item.title.strip() if item.title else None
        body_txt = item.body.strip()
        if not body_txt and not title:
            continue
        aid = item.activity_id
        if aid is None and payload.auto_match:
            aid = _match_activity(session, item.day, item.category, title)
        if aid is not None:
            matched += 1
        existing = session.scalars(
            select(m.TrainingNote).where(
                m.TrainingNote.day == item.day,
                m.TrainingNote.category == item.category,
                m.TrainingNote.title == title,
            )
        ).first()
        if existing is not None:
            existing.body = body_txt or title or ""
            if aid is not None:
                existing.activity_id = aid
            existing.updated_at = datetime.now(UTC)
            updated += 1
        else:
            session.add(
                m.TrainingNote(
                    day=item.day,
                    activity_id=aid,
                    category=item.category,
                    title=title,
                    body=body_txt or title or "",
                )
            )
            inserted += 1
    session.commit()
    return BulkNoteImportOut(inserted=inserted, updated=updated, matched_activities=matched)
