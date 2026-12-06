"""Track & racing analytics: sprint/anaerobic progression, torque-cadence profile, race log."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Query

from garminizer.analytics import curves, cycling
from garminizer.api.deps import RangeDep, SessionDep, rows
from garminizer.api.schemas import Model

router = APIRouter(prefix="/api/track", tags=["track"])

TRACK_NAME_REGEX = r"(tnr|keirin|kierin|omnium|velodrome|pursuit|match sprint)"
# San Diego Velodrome (Balboa Park) GPS bounding box
VELODROME_GPS_SQL = (
    "(a.start_lat BETWEEN 32.734 AND 32.740 AND a.start_lon BETWEEN -117.144 AND -117.137)"
)
TRACK_GEAR_SQL = (
    "EXISTS (SELECT 1 FROM garmin.activity_gear ag "
    "JOIN garmin.gear g ON g.uuid = ag.gear_uuid "
    "WHERE ag.activity_id = a.activity_id "
    "AND COALESCE(g.display_name, '') ~* '(track|bxt|velodrome)')"
)
TRACK_SESSION_SQL = (
    f"({TRACK_GEAR_SQL} OR {VELODROME_GPS_SQL} "
    f"OR COALESCE(a.strava_name, a.name, '') ~* '{TRACK_NAME_REGEX}')"
)


class TrackProgressionPoint(Model):
    day: date
    rides: int
    p1s_w: float | None
    p5s_w: float | None
    p15s_w: float | None
    p30s_w: float | None
    p60s_w: float | None
    p300s_w: float | None
    cp_w: float | None
    w_prime_kj: float | None


class CadenceBinOut(Model):
    cadence_rpm: int
    peak_power_w: float
    p95_power_w: float
    peak_torque_nm: float
    samples: int


class TrackRaceRow(Model):
    activity_id: int
    day: date
    name: str
    is_strava_race: bool
    gear_name: str | None
    duration_s: float | None
    avg_power_w: float | None
    np_w: float | None
    max_cadence: float | None
    p1s_w: float | None
    p5s_w: float | None
    p15s_w: float | None
    p30s_w: float | None
    p60s_w: float | None
    p300s_w: float | None


class TrackSummary(Model):
    scope: str
    race_count: int
    optimal_cadence_rpm: int | None
    peak_torque_nm: float | None
    max_cadence_rpm: int | None
    progression: list[TrackProgressionPoint]
    cadence_profile: list[CadenceBinOut]
    races: list[TrackRaceRow]


def _scope_sql(scope: Literal["races", "track", "all"]) -> str:
    if scope == "track":
        return f"AND {TRACK_SESSION_SQL}"
    if scope == "races":
        return f"AND (a.strava_workout_type = 11 OR {TRACK_SESSION_SQL})"
    return ""


def _month_steps(start: date, end: date) -> list[date]:
    if start > end:
        return []
    out: list[date] = []
    cur = date(start.year, start.month, 1)
    while cur <= end:
        if cur >= start:
            out.append(cur)
        cur = date(cur.year + (1 if cur.month == 12 else 0), (cur.month % 12) + 1, 1)
    if not out or out[-1] != end:
        out.append(end)
    return out


def _build_progression(
    efforts: list[dict[str, Any]], start: date, end: date, window_days: int = 90
) -> list[TrackProgressionPoint]:
    by_day: dict[date, dict[int, float]] = defaultdict(dict)
    rides_by_day: dict[date, set[int]] = defaultdict(set)
    for r in efforts:
        d_day: date = r["day"]
        dur = int(r["duration_s"])
        val = float(r["value"])
        rides_by_day[d_day].add(int(r["activity_id"]))
        prev = by_day[d_day].get(dur)
        if prev is None or val > prev:
            by_day[d_day][dur] = val
    days_sorted = sorted(by_day)

    points: list[TrackProgressionPoint] = []
    for step_day in _month_steps(start, end):
        win_start = step_day - timedelta(days=window_days - 1)
        lo = bisect_right(days_sorted, win_start - timedelta(days=1))
        hi = bisect_right(days_sorted, step_day)
        best: dict[int, float] = {}
        ride_ids: set[int] = set()
        for d in days_sorted[lo:hi]:
            ride_ids |= rides_by_day[d]
            for dur, val in by_day[d].items():
                if dur not in best or val > best[dur]:
                    best[dur] = val
        if not best:
            continue
        running = 0.0
        for dur in sorted(best, reverse=True):
            running = max(running, best[dur])
            best[dur] = round(running, 1)
        fit = cycling.fit_cp_wprime(best)
        points.append(
            TrackProgressionPoint(
                day=step_day,
                rides=len(ride_ids),
                p1s_w=best.get(1),
                p5s_w=best.get(5),
                p15s_w=best.get(15),
                p30s_w=best.get(30),
                p60s_w=best.get(60),
                p300s_w=best.get(300),
                cp_w=fit.cp_w if fit else None,
                w_prime_kj=round(fit.w_prime_j / 1000.0, 1) if fit else None,
            )
        )
    return points


@router.get("/summary", response_model=TrackSummary)
def track_summary(
    session: SessionDep,
    rng: RangeDep,
    scope: Annotated[Literal["races", "track", "all"], Query()] = "races",
) -> TrackSummary:
    """Track & racing dashboard: sprint progression, torque-cadence profile, and race log."""
    scope_clause = _scope_sql(scope)
    lookback = rng.start - timedelta(days=90)

    efforts = rows(
        session,
        f"""
        SELECT a.activity_id, a.start_time_local::date AS day, b.duration_s, b.value
        FROM garmin.activity a
        JOIN garmin.activity_best_effort b ON b.activity_id = a.activity_id
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND b.metric = 'power'
          AND b.duration_s IN (
            1, 5, 15, 30, 60, 120, 180, 300, 360, 480, 600, 900, 1200, 1800, 2700, 3600
          )
          AND a.start_time_local::date BETWEEN :lookback AND :end
          {scope_clause}
        ORDER BY day
        """,  # noqa: S608 - constant scope SQL
        lookback=lookback,
        end=rng.end,
    )
    progression = _build_progression(efforts, rng.start, rng.end)

    race_rows = rows(
        session,
        f"""
        SELECT a.activity_id,
               a.start_time_local::date AS day,
               COALESCE(a.strava_name, a.name, 'Ride') AS name,
               (a.strava_workout_type = 11) AS is_strava_race,
               (SELECT g.display_name FROM garmin.activity_gear ag
                JOIN garmin.gear g ON g.uuid = ag.gear_uuid
                WHERE ag.activity_id = a.activity_id LIMIT 1) AS gear_name,
               a.duration_s,
               a.avg_power_w,
               a.normalized_power_w AS np_w,
               a.max_cadence,
               MAX(CASE WHEN b.duration_s = 1 THEN b.value END) AS p1s_w,
               MAX(CASE WHEN b.duration_s = 5 THEN b.value END) AS p5s_w,
               MAX(CASE WHEN b.duration_s = 15 THEN b.value END) AS p15s_w,
               MAX(CASE WHEN b.duration_s = 30 THEN b.value END) AS p30s_w,
               MAX(CASE WHEN b.duration_s = 60 THEN b.value END) AS p60s_w,
               MAX(CASE WHEN b.duration_s = 300 THEN b.value END) AS p300s_w
        FROM garmin.activity a
        LEFT JOIN garmin.activity_best_effort b
          ON b.activity_id = a.activity_id AND b.metric = 'power'
         AND b.duration_s IN (1, 5, 15, 30, 60, 300)
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND a.start_time_local::date BETWEEN :start AND :end
          {scope_clause}
        GROUP BY a.activity_id, a.start_time_local, a.strava_name, a.name,
                 a.strava_workout_type, a.duration_s, a.avg_power_w,
                 a.normalized_power_w, a.max_cadence
        ORDER BY a.start_time_local DESC
        LIMIT 120
        """,  # noqa: S608 - constant scope SQL
        start=rng.start,
        end=rng.end,
    )
    races = [
        TrackRaceRow(
            activity_id=int(r["activity_id"]),
            day=r["day"],
            name=str(r["name"]),
            is_strava_race=bool(r["is_strava_race"]),
            gear_name=str(r["gear_name"]) if r["gear_name"] else None,
            duration_s=float(r["duration_s"]) if r["duration_s"] is not None else None,
            avg_power_w=round(float(r["avg_power_w"]), 0) if r["avg_power_w"] is not None else None,
            np_w=round(float(r["np_w"]), 0) if r["np_w"] is not None else None,
            max_cadence=round(float(r["max_cadence"]), 0) if r["max_cadence"] is not None else None,
            p1s_w=round(float(r["p1s_w"]), 0) if r["p1s_w"] is not None else None,
            p5s_w=round(float(r["p5s_w"]), 0) if r["p5s_w"] is not None else None,
            p15s_w=round(float(r["p15s_w"]), 0) if r["p15s_w"] is not None else None,
            p30s_w=round(float(r["p30s_w"]), 0) if r["p30s_w"] is not None else None,
            p60s_w=round(float(r["p60s_w"]), 0) if r["p60s_w"] is not None else None,
            p300s_w=round(float(r["p300s_w"]), 0) if r["p300s_w"] is not None else None,
        )
        for r in race_rows
    ]

    # Torque-cadence profile from up to 60 most recent matching rides with samples.
    sample_aids = [r.activity_id for r in races[:60]]
    cad_bins: list[CadenceBinOut] = []
    opt_cad: int | None = None
    peak_trq: float | None = None
    max_cad: int | None = None
    if sample_aids:
        s_rows = rows(
            session,
            """
            SELECT power_w, cadence
            FROM garmin.activity_sample
            WHERE activity_id = ANY(:aids)
              AND power_w IS NOT NULL AND power_w > 0
              AND cadence IS NOT NULL AND cadence >= 55 AND cadence <= 150
            """,
            aids=sample_aids,
        )
        if s_rows:
            pw = curves.clean_power(
                np.array([float(r["power_w"]) for r in s_rows], dtype=np.float64)
            )
            cd = np.array([float(r["cadence"]) for r in s_rows], dtype=np.float64)
            bins = cycling.torque_cadence_profile(pw, cd)
            cad_bins = [
                CadenceBinOut(
                    cadence_rpm=b.cadence_rpm,
                    peak_power_w=b.peak_power_w,
                    p95_power_w=b.p95_power_w,
                    peak_torque_nm=b.peak_torque_nm,
                    samples=b.samples,
                )
                for b in bins
            ]
            if bins:
                best_p_bin = max(bins, key=lambda b: b.peak_power_w)
                opt_cad = best_p_bin.cadence_rpm
                peak_trq = max(b.peak_torque_nm for b in bins)
                max_cad = max(b.cadence_rpm for b in bins)

    return TrackSummary(
        scope=scope,
        race_count=len(races),
        optimal_cadence_rpm=opt_cad,
        peak_torque_nm=peak_trq,
        max_cadence_rpm=max_cad,
        progression=progression,
        cadence_profile=cad_bins,
        races=races,
    )
