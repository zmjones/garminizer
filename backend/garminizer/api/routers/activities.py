"""Activities: filterable list, totals, detail, downsampled streams and per-activity curves."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from garminizer.analytics import curves, cycling, physio
from garminizer.analytics.series import lttb
from garminizer.api.activity_sql import (
    SUMMARY_COLUMNS,
    ActivityFilter,
    ActivityFilterDep,
    moving_time,
)
from garminizer.api.deps import ClockDep, RangeDep, SessionDep, one, rows
from garminizer.api.schemas import ActivitySummary, Model

router = APIRouter(prefix="/api/activities", tags=["activities"])

SORTS = {
    "start_time": "a.start_time_utc",
    "distance": "a.distance_m",
    "duration": "a.duration_s",
    "load": "a.training_load",
    "elevation": "a.elevation_gain_m",
    "avg_hr": "a.avg_hr",
    "pace": "a.avg_speed_mps",
}


class ActivityList(Model):
    total: int
    items: list[ActivitySummary]


class SportTotals(Model):
    sport_group: str
    activities: int
    distance_m: float | None
    duration_s: float | None = Field(description="Elapsed time")
    moving_s: float | None = Field(description="Moving time (elapsed when an activity has none)")
    elevation_gain_m: float | None
    training_load: float | None
    calories: float | None


class Lap(Model):
    lap_index: int
    start_time_utc: datetime | None
    duration_s: float | None
    moving_s: float | None
    distance_m: float | None
    avg_speed_mps: float | None
    max_speed_mps: float | None
    avg_hr: int | None
    max_hr: int | None
    avg_cadence: float | None
    avg_power_w: float | None
    elevation_gain_m: float | None
    elevation_loss_m: float | None
    intensity: str | None


class Split(Model):
    split_index: int
    distance_m: float
    duration_s: float
    avg_hr: float | None
    avg_cadence: float | None
    avg_power_w: float | None
    elevation_gain_m: float | None
    elevation_loss_m: float | None


class Zone(Model):
    kind: str
    zone: int
    seconds: float
    low_value: float | None


class Weather(Model):
    temperature_c: float | None
    apparent_temperature_c: float | None
    humidity_pct: float | None
    wind_speed_mps: float | None
    wind_direction_deg: float | None
    condition: str | None


class GearRef(Model):
    uuid: str
    gear_type: str
    display_name: str | None


class Track(Model):
    points: list[list[float]]
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float


class ActivityDetail(ActivitySummary):
    description: str | None
    elapsed_s: float | None
    elevation_loss_m: float | None
    min_elevation_m: float | None
    max_elevation_m: float | None
    max_speed_mps: float | None
    avg_cadence: float | None
    max_cadence: float | None
    max_power_w: float | None
    training_stress_score: float | None
    intensity_factor: float | None
    exclude_power: bool = False
    exclude_hr: bool = False
    exclude_speed: bool = False
    strava_id: int | None = None
    strava_name: str | None = None
    trimp: float | None
    avg_temperature_c: float | None
    avg_respiration: float | None
    avg_stride_length_m: float | None
    avg_vertical_oscillation_cm: float | None
    avg_ground_contact_ms: float | None
    avg_vertical_ratio: float | None
    steps: int | None
    pool_length_m: float | None
    active_lengths: int | None
    avg_swolf: float | None
    total_sets: int | None
    total_reps: int | None
    moderate_intensity_min: int | None
    vigorous_intensity_min: int | None
    body_battery_delta: int | None
    water_estimated_ml: float | None
    aerobic_decoupling_pct: float | None
    efficiency_factor: float | None
    has_samples: bool
    laps: list[Lap]
    splits_km: list[Split]
    splits_mi: list[Split]
    zones: list[Zone]
    weather: Weather | None
    gear: list[GearRef]
    track: Track | None
    previous_id: int | None
    next_id: int | None


class Streams(Model):
    """Aligned, downsampled series; every list has the same length (null = not recorded)."""

    points: int
    source_points: int
    t_s: list[float]
    distance_m: list[float | None]
    hr: list[float | None]
    speed_mps: list[float | None]
    altitude_m: list[float | None]
    cadence: list[float | None]
    power_w: list[float | None]
    temperature_c: list[float | None]
    lat: list[float | None]
    lon: list[float | None]


class CurvePoint(Model):
    duration_s: int
    value: float
    best: float | None


class ActivityCurve(Model):
    metric: str
    points: list[CurvePoint]


@router.get("", response_model=ActivityList)
def list_activities(
    session: SessionDep,
    flt: ActivityFilterDep,
    q: Annotated[str | None, Query(max_length=100, description="Name contains")] = None,
    sort: Annotated[Literal[tuple(SORTS)], Query()] = "start_time",  # type: ignore[valid-type]
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActivityList:
    where, params = flt.sql()
    if q:
        where += " AND COALESCE(a.strava_name, a.name) ILIKE :q"
        params["q"] = f"%{q}%"
    total = one(session, f"SELECT count(*) AS n FROM garmin.activity a WHERE {where}", **params)  # noqa: S608
    items = rows(
        session,
        f"SELECT {SUMMARY_COLUMNS} FROM garmin.activity a WHERE {where} "  # noqa: S608 - whitelisted
        f"ORDER BY {SORTS[sort]} {order.upper()} NULLS LAST, a.activity_id DESC "
        "LIMIT :limit OFFSET :offset",
        limit=limit,
        offset=offset,
        **params,
    )
    return ActivityList(
        total=total["n"] if total else 0, items=[ActivitySummary(**r) for r in items]
    )


@router.get("/totals", response_model=list[SportTotals])
def totals(session: SessionDep, rng: RangeDep) -> list[SportTotals]:
    where, params = ActivityFilter(rng.start, rng.end).sql()
    data = rows(
        session,
        f"""
        SELECT a.sport_group, count(*) AS activities, sum(a.distance_m) AS distance_m,
               sum(a.duration_s) AS duration_s, sum({moving_time()}) AS moving_s,
               sum(a.elevation_gain_m) AS elevation_gain_m,
               sum(a.training_load) AS training_load, sum(a.calories) AS calories
        FROM garmin.activity a WHERE {where}
        GROUP BY a.sport_group ORDER BY count(*) DESC
        """,  # noqa: S608 - fixed fragments, values are bound
        **params,
    )
    return [SportTotals(**r) for r in data]


@router.get("/{activity_id}", response_model=ActivityDetail)
def activity_detail(activity_id: int, session: SessionDep) -> ActivityDetail:
    a = one(
        session,
        f"SELECT {SUMMARY_COLUMNS}, a.* FROM garmin.activity a WHERE a.activity_id = :id",  # noqa: S608
        id=activity_id,
    )
    if a is None:
        raise HTTPException(status_code=404, detail="activity not found")
    p = {"id": activity_id}
    laps = rows(
        session, "SELECT * FROM garmin.activity_lap WHERE activity_id = :id ORDER BY lap_index", **p
    )
    splits = rows(
        session,
        "SELECT * FROM garmin.activity_split WHERE activity_id = :id ORDER BY unit, split_index",
        **p,
    )
    zones = rows(
        session,
        "SELECT * FROM garmin.activity_zone WHERE activity_id = :id ORDER BY kind, zone",
        **p,
    )
    weather = one(session, "SELECT * FROM garmin.activity_weather WHERE activity_id = :id", **p)
    gear = rows(
        session,
        "SELECT g.uuid, g.gear_type, g.display_name FROM garmin.activity_gear ag "
        "JOIN garmin.gear g ON g.uuid = ag.gear_uuid WHERE ag.activity_id = :id",
        **p,
    )
    track = one(session, "SELECT * FROM garmin.activity_track WHERE activity_id = :id", **p)
    nav = one(
        session,
        """
        SELECT (SELECT activity_id FROM garmin.activity WHERE start_time_utc < :t
                ORDER BY start_time_utc DESC LIMIT 1) AS previous_id,
               (SELECT activity_id FROM garmin.activity WHERE start_time_utc > :t
                ORDER BY start_time_utc LIMIT 1) AS next_id
        """,
        t=a["start_time_utc"],
    )
    return ActivityDetail(
        **a,
        laps=[Lap(**r) for r in laps],
        splits_km=[Split(**r) for r in splits if r["unit"] == "km"],
        splits_mi=[Split(**r) for r in splits if r["unit"] == "mi"],
        zones=[Zone(**r) for r in zones],
        weather=Weather(**weather) if weather else None,
        gear=[GearRef(**g) for g in gear],
        track=Track(**track) if track else None,
        previous_id=nav["previous_id"] if nav else None,
        next_id=nav["next_id"] if nav else None,
    )


def _col(values: list[Any]) -> np.ndarray[Any, np.dtype[np.float64]]:
    return np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)


def _out(a: np.ndarray[Any, Any], idx: np.ndarray[Any, Any], nd: int) -> list[float | None]:
    return [None if not np.isfinite(v) else round(float(v), nd) for v in a[idx]]


class ActivityExclusions(Model):
    activity_id: int
    exclude_power: bool
    exclude_hr: bool
    exclude_speed: bool


class ActivityExclusionsPatch(Model):
    exclude_power: bool | None = None
    exclude_hr: bool | None = None
    exclude_speed: bool | None = None


@router.patch("/{activity_id}/exclusions", response_model=ActivityExclusions)
def patch_activity_exclusions(
    activity_id: int,
    body: ActivityExclusionsPatch,
    session: SessionDep,
    clock: ClockDep,
) -> ActivityExclusions:
    """Toggle per-activity outlier exclusions and recompute derived curves/load."""
    from garminizer import models as m  # noqa: PLC0415
    from garminizer.analytics import pipeline  # noqa: PLC0415

    activity = session.get(m.Activity, activity_id)
    if activity is None:
        raise HTTPException(status_code=404, detail="activity not found")
    if body.exclude_power is not None:
        activity.exclude_power = body.exclude_power
    if body.exclude_hr is not None:
        activity.exclude_hr = body.exclude_hr
    if body.exclude_speed is not None:
        activity.exclude_speed = body.exclude_speed
    session.flush()
    params = pipeline.AthleteParams.from_db(session)
    pipeline.process_activity(session, activity, params, pipeline.PipelineReport())
    pipeline.refresh_daily_load(session, params, clock.today())
    session.commit()
    return ActivityExclusions(
        activity_id=activity.activity_id,
        exclude_power=activity.exclude_power,
        exclude_hr=activity.exclude_hr,
        exclude_speed=activity.exclude_speed,
    )


@router.get("/{activity_id}/streams", response_model=Streams)
def activity_streams(
    activity_id: int,
    session: SessionDep,
    points: Annotated[int, Query(ge=50, le=10_000)] = 1500,
) -> Streams:
    act = one(
        session,
        "SELECT sport_group FROM garmin.activity WHERE activity_id = :id",
        id=activity_id,
    )
    if act is None:
        raise HTTPException(status_code=404, detail="activity not found")
    data = rows(
        session,
        "SELECT t_s, distance_m, hr, speed_mps, altitude_m, cadence, power_w, temperature_c, "
        "lat, lon FROM garmin.activity_sample WHERE activity_id = :id ORDER BY t_s",
        id=activity_id,
    )
    if not data:
        return Streams(
            points=0,
            source_points=0,
            t_s=[],
            distance_m=[],
            hr=[],
            speed_mps=[],
            altitude_m=[],
            cadence=[],
            power_w=[],
            temperature_c=[],
            lat=[],
            lon=[],
        )
    cols = {k: _col([r[k] for r in data]) for k in data[0]}
    cols["power_w"] = curves.clean_power(cols["power_w"])
    cols["hr"] = curves.clean_hr(cols["hr"])
    cols["speed_mps"] = curves.clean_speed(cols["speed_mps"], sport_group=str(act["sport_group"]))
    t = cols["t_s"]
    key = next(
        (
            cols[k]
            for k in ("hr", "speed_mps", "altitude_m", "power_w")
            if np.isfinite(cols[k]).any()
        ),
        np.zeros_like(t),
    )
    idx = lttb(t, key, points)
    return Streams(
        points=len(idx),
        source_points=len(t),
        t_s=[float(v) for v in t[idx]],
        distance_m=_out(cols["distance_m"], idx, 1),
        hr=_out(cols["hr"], idx, 0),
        speed_mps=_out(cols["speed_mps"], idx, 3),
        altitude_m=_out(cols["altitude_m"], idx, 1),
        cadence=_out(cols["cadence"], idx, 0),
        power_w=_out(cols["power_w"], idx, 0),
        temperature_c=_out(cols["temperature_c"], idx, 1),
        lat=_out(cols["lat"], idx, 6),
        lon=_out(cols["lon"], idx, 6),
    )


class RidePeakOut(Model):
    duration_s: int
    value: float
    wkg: float | None = None
    start_s: int
    end_s: int
    avg_power_w: float | None = None
    avg_hr: float | None = None
    avg_grade_pct: float | None = None
    elevation_gain_m: float | None = None


class RideDurabilitySplitOut(Model):
    after_kj: int
    best_300s_w: float | None
    best_1200s_w: float | None


class TrackHeatOut(Model):
    index: int
    start_s: int
    end_s: int
    duration_s: int
    avg_power_w: float | None = None
    np_w: float | None = None
    p1s_w: float | None = None
    p5s_w: float | None = None
    p15s_w: float | None = None
    p30s_w: float | None = None
    p60s_w: float | None = None
    avg_cadence: float | None = None
    max_cadence: float | None = None
    min_w_bal_pct: float | None = None


class CadenceBinOut(Model):
    cadence_rpm: int
    peak_power_w: float
    p95_power_w: float
    peak_torque_nm: float
    samples: int


class ActivityAnalysis(Model):
    activity_id: int
    weight_kg: float | None
    cp_w: float | None
    w_prime_kj: float | None
    work_kj: float | None
    work_above_cp_kj: float | None
    np_w: float | None
    xpower_w: float | None
    vi: float | None
    min_w_bal_pct: float | None
    matches_burned: int
    surges_150_cp: int = 0
    surges_200_cp: int = 0
    fatigued_5s_w: float | None = None
    fatigued_15s_w: float | None = None
    power_peaks: list[RidePeakOut]
    vam_peaks: list[RidePeakOut]
    durability: list[RideDurabilitySplitOut]
    heats: list[TrackHeatOut]
    cadence_profile: list[CadenceBinOut]
    w_bal_t_s: list[float]
    w_bal_pct: list[float]


def _ride_cp_and_weight(
    session: SessionDep, day: datetime
) -> tuple[float | None, float | None, float | None]:
    """Return (weight_kg, cp_w, w_prime_j) anchored to the 90-day window ending on ``day``."""
    w_row = one(
        session,
        """
        SELECT COALESCE(
          (SELECT weight_kg FROM garmin.body_composition
           WHERE weight_kg IS NOT NULL AND measured_at <= :day
           ORDER BY measured_at DESC LIMIT 1),
          (SELECT weight_kg FROM garmin.body_composition
           WHERE weight_kg IS NOT NULL ORDER BY measured_at ASC LIMIT 1),
          (SELECT weight_kg FROM garmin.athlete WHERE id = 1)
        ) AS weight_kg
        """,
        day=day,
    )
    weight_kg = (
        round(float(w_row["weight_kg"]), 1)
        if w_row and w_row.get("weight_kg") is not None
        else None
    )
    cut = day - timedelta(days=90)
    mmp_rows = rows(
        session,
        """
        SELECT b.duration_s, MAX(b.value) AS value
        FROM garmin.activity a
        JOIN garmin.activity_best_effort b ON b.activity_id = a.activity_id
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND b.metric = 'power'
          AND b.duration_s BETWEEN 120 AND 1200
          AND a.start_time_local BETWEEN :cut AND :day
        GROUP BY b.duration_s
        """,
        cut=cut,
        day=day,
    )
    fit = cycling.fit_cp_wprime({int(r["duration_s"]): float(r["value"]) for r in mmp_rows})
    if fit is not None:
        return weight_kg, fit.cp_w, fit.w_prime_j
    ftp_row = one(session, "SELECT ftp_w FROM garmin.athlete WHERE id = 1")
    if ftp_row and ftp_row.get("ftp_w") is not None:
        return weight_kg, float(ftp_row["ftp_w"]), 20_000.0
    return weight_kg, None, None


def _track_analysis_fields(
    pwr_1hz: np.ndarray[Any, np.dtype[np.float64]] | None,
    *,
    cad_1hz: np.ndarray[Any, np.dtype[np.float64]] | None,
    spd_1hz: np.ndarray[Any, np.dtype[np.float64]] | None,
    bal_full: np.ndarray[Any, np.dtype[np.float64]] | None,
    t0: int,
    cp_w: float | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "surges_150_cp": 0,
        "surges_200_cp": 0,
        "fatigued_5s_w": None,
        "fatigued_15s_w": None,
        "heats": [],
        "cadence_profile": [],
    }
    if pwr_1hz is None or pwr_1hz.size == 0:
        return out
    surges = cycling.surge_and_fatigued_sprint_summary(pwr_1hz, bal_full, cp_w)
    out["surges_150_cp"] = surges.surges_150_cp
    out["surges_200_cp"] = surges.surges_200_cp
    out["fatigued_5s_w"] = surges.fatigued_5s_w
    out["fatigued_15s_w"] = surges.fatigued_15s_w
    heats = cycling.detect_heats(
        pwr_1hz, cadence_1hz=cad_1hz, speed_1hz=spd_1hz, w_bal_pct=bal_full, t0_s=t0
    )
    if len(heats) >= 2:
        out["heats"] = [TrackHeatOut(**h.__dict__) for h in heats]
    if cad_1hz is not None and cad_1hz.size == pwr_1hz.size:
        out["cadence_profile"] = [
            CadenceBinOut(**b.__dict__) for b in cycling.torque_cadence_profile(pwr_1hz, cad_1hz)
        ]
    return out


def _power_analysis_fields(
    pwr_1hz: np.ndarray[Any, np.dtype[np.float64]] | None,
    hr_1hz: np.ndarray[Any, np.dtype[np.float64]] | None,
    *,
    cad_1hz: np.ndarray[Any, np.dtype[np.float64]] | None = None,
    spd_1hz: np.ndarray[Any, np.dtype[np.float64]] | None = None,
    t0: int,
    weight_kg: float | None,
    cp_w: float | None,
    w_prime_j: float | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "work_kj": None,
        "work_above_cp_kj": None,
        "np_w": None,
        "xpower_w": None,
        "vi": None,
        "min_w_bal_pct": None,
        "matches_burned": 0,
        "power_peaks": [],
        "durability": [],
        "w_bal_t_s": [],
        "w_bal_pct": [],
        **_track_analysis_fields(None, cad_1hz=None, spd_1hz=None, bal_full=None, t0=t0, cp_w=cp_w),
    }
    if pwr_1hz is None or pwr_1hz.size == 0:
        return out
    fin_p = pwr_1hz[np.isfinite(pwr_1hz) & (pwr_1hz >= 0)]
    if fin_p.size > 0:
        out["work_kj"] = round(float(np.sum(fin_p)) / 1000.0, 0)
        avg_p = float(np.mean(fin_p))
        np_raw = physio.normalized_power(pwr_1hz)
        xp_raw = cycling.xpower(pwr_1hz)
        out["np_w"] = round(np_raw, 1) if np_raw is not None else None
        out["xpower_w"] = round(xp_raw, 1) if xp_raw is not None else None
        if np_raw is not None and avg_p > 0:
            out["vi"] = round(np_raw / avg_p, 2)
    bal_full: np.ndarray[Any, np.dtype[np.float64]] | None = None
    if cp_w is not None and w_prime_j is not None:
        above = np.maximum(np.where(np.isfinite(pwr_1hz), pwr_1hz - cp_w, 0.0), 0.0)
        out["work_above_cp_kj"] = round(float(np.sum(above)) / 1000.0, 1)
        bal, min_w_bal, matches = cycling.w_prime_balance(pwr_1hz, cp_w, w_prime_j)
        bal_full = bal
        t_grid = np.arange(bal.size, dtype=np.float64) + float(t0)
        idx = lttb(t_grid, bal, 600)
        out["min_w_bal_pct"] = min_w_bal
        out["matches_burned"] = matches
        out["w_bal_t_s"] = [float(v) for v in t_grid[idx]]
        out["w_bal_pct"] = [round(float(v), 1) for v in bal[idx]]
    out["power_peaks"] = [
        RidePeakOut(
            duration_s=pk.duration_s,
            value=pk.value,
            wkg=round(pk.value / weight_kg, 2) if weight_kg else None,
            start_s=pk.start_s,
            end_s=pk.end_s,
            avg_power_w=pk.avg_power_w,
            avg_hr=pk.avg_hr,
        )
        for pk in cycling.ride_power_peaks(pwr_1hz, hr_1hz=hr_1hz, t0_s=t0)
    ]
    out["durability"] = [
        RideDurabilitySplitOut(
            after_kj=sp.after_kj, best_300s_w=sp.best_300s_w, best_1200s_w=sp.best_1200s_w
        )
        for sp in cycling.durability_splits(pwr_1hz)
    ]
    out.update(
        _track_analysis_fields(
            pwr_1hz, cad_1hz=cad_1hz, spd_1hz=spd_1hz, bal_full=bal_full, t0=t0, cp_w=cp_w
        )
    )
    return out


@router.get("/{activity_id}/analysis", response_model=ActivityAnalysis)
def activity_analysis(activity_id: int, session: SessionDep) -> ActivityAnalysis:
    """Sauce-style cycling physics: peak power/VAM windows, W'bal, xPower, VI, and durability."""
    act = one(
        session,
        """
        SELECT activity_id, start_time_local, avg_power_w, exclude_power, exclude_hr,
               exclude_speed, sport_group
        FROM garmin.activity WHERE activity_id = :id
        """,
        id=activity_id,
    )
    if act is None:
        raise HTTPException(status_code=404, detail="activity not found")
    weight_kg, cp_w, w_prime_j = _ride_cp_and_weight(session, act["start_time_local"])
    sample_rows = rows(
        session,
        """
        SELECT t_s, distance_m, altitude_m, hr, power_w, cadence, speed_mps
        FROM garmin.activity_sample WHERE activity_id = :id ORDER BY t_s
        """,
        id=activity_id,
    )
    if not sample_rows:
        return ActivityAnalysis(
            activity_id=activity_id,
            weight_kg=weight_kg,
            cp_w=cp_w,
            w_prime_kj=round(w_prime_j / 1000.0, 1) if w_prime_j else None,
            vam_peaks=[],
            **_power_analysis_fields(None, None, t0=0, weight_kg=None, cp_w=None, w_prime_j=None),
        )
    t_raw = _col([r["t_s"] for r in sample_rows])
    t0 = int(t_raw[0]) if t_raw.size and np.isfinite(t_raw[0]) else 0
    hr_raw = (
        curves.clean_hr(_col([r["hr"] for r in sample_rows])) if not act["exclude_hr"] else None
    )
    hr_1hz = curves.resample_1hz(t_raw, hr_raw) if hr_raw is not None else None
    alt_1hz = curves.resample_1hz(t_raw, _col([r["altitude_m"] for r in sample_rows]))
    dist_1hz = curves.resample_1hz(t_raw, _col([r["distance_m"] for r in sample_rows]))
    cad_1hz = curves.resample_1hz(t_raw, _col([r["cadence"] for r in sample_rows]))
    spd_raw = (
        curves.clean_speed(
            _col([r["speed_mps"] for r in sample_rows]),
            sport_group=str(act["sport_group"]),
        )
        if not act["exclude_speed"]
        else None
    )
    spd_1hz = curves.resample_1hz(t_raw, spd_raw) if spd_raw is not None else None

    pwr_1hz: np.ndarray[Any, np.dtype[np.float64]] | None = None
    if not act["exclude_power"]:
        p_clean = curves.clean_power(_col([r["power_w"] for r in sample_rows]))
        if np.isfinite(p_clean).sum() >= 10 and float(np.nanmax(p_clean)) > 0:
            pwr_1hz = curves.resample_1hz(t_raw, p_clean)

    power_fields = _power_analysis_fields(
        pwr_1hz,
        hr_1hz,
        cad_1hz=cad_1hz,
        spd_1hz=spd_1hz,
        t0=t0,
        weight_kg=weight_kg,
        cp_w=cp_w,
        w_prime_j=w_prime_j,
    )
    vam_peaks = [
        RidePeakOut(
            duration_s=pk.duration_s,
            value=pk.value,
            wkg=round(pk.avg_power_w / weight_kg, 2)
            if (weight_kg and pk.avg_power_w is not None)
            else None,
            start_s=pk.start_s,
            end_s=pk.end_s,
            avg_power_w=pk.avg_power_w,
            avg_hr=pk.avg_hr,
            avg_grade_pct=pk.avg_grade_pct,
            elevation_gain_m=pk.elevation_gain_m,
        )
        for pk in cycling.ride_vam_peaks(
            alt_1hz, dist_1hz, power_1hz=pwr_1hz, hr_1hz=hr_1hz, t0_s=t0
        )
    ]

    return ActivityAnalysis(
        activity_id=activity_id,
        weight_kg=weight_kg,
        cp_w=cp_w,
        w_prime_kj=round(w_prime_j / 1000.0, 1) if w_prime_j else None,
        vam_peaks=vam_peaks,
        **power_fields,
    )


@router.get("/{activity_id}/curve", response_model=ActivityCurve)
def activity_curve(
    activity_id: int,
    session: SessionDep,
    metric: Annotated[Literal["power", "speed", "hr"], Query()] = "speed",
) -> ActivityCurve:
    data = rows(
        session,
        """
        SELECT e.duration_s, e.value,
               (SELECT max(b.value) FROM garmin.activity_best_effort b
                JOIN garmin.activity x ON x.activity_id = b.activity_id
                WHERE b.metric = e.metric AND b.duration_s = e.duration_s
                  AND x.sport_group = a.sport_group
                  AND ((e.metric = 'power' AND NOT x.exclude_power)
                    OR (e.metric = 'hr' AND NOT x.exclude_hr)
                    OR (e.metric = 'speed' AND NOT x.exclude_speed))) AS best
        FROM garmin.activity_best_effort e JOIN garmin.activity a USING (activity_id)
        WHERE e.activity_id = :id AND e.metric = :metric
        ORDER BY e.duration_s
        """,
        id=activity_id,
        metric=metric,
    )
    return ActivityCurve(metric=metric, points=[CurvePoint(**r) for r in data])
