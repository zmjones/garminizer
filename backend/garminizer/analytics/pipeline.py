"""Apply the analytics to stored data: per-activity derived tables and the daily load series.

Idempotent: re-running replaces an activity's derived rows. Activities are (re)processed when
their `analytics_version` is older than ANALYTICS_VERSION, or when forced.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from garminizer import models as m
from garminizer.analytics import FloatArray, curves, cycling, geo, load, physio, series
from garminizer.sports import DISTANCE_GROUPS

ANALYTICS_VERSION = 5
TILE_ZOOM = 14
TRACK_MAX_POINTS = 600
_SAMPLE_COLS = (
    "t_s",
    "hr",
    "speed_mps",
    "distance_m",
    "altitude_m",
    "power_w",
    "lat",
    "lon",
    "cadence",
)


@dataclass(frozen=True)
class AthleteParams:
    hr_rest: float
    hr_max: float
    hr_floors: tuple[float, ...]
    ftp_w: float | None
    sex: str
    weight_kg: float | None = None

    @classmethod
    def from_db(cls, session: Session) -> AthleteParams:
        a = session.scalar(select(m.Athlete))
        observed_p98 = session.scalar(
            select(func.percentile_cont(0.98).within_group(m.Activity.max_hr)).where(
                m.Activity.exclude_hr.is_(False),
                m.Activity.max_hr.is_not(None),
                m.Activity.max_hr <= 220,
            )
        )
        median_rhr = session.scalar(
            select(func.percentile_cont(0.5).within_group(m.DailySummary.resting_hr))
        )
        hr_max = float(
            (a.max_hr if a and a.max_hr else None)
            or (min(float(observed_p98), 215.0) if observed_p98 else None)
            or 190
        )
        hr_rest = float((a.resting_hr if a and a.resting_hr else None) or median_rhr or 60)
        floors: tuple[float, ...]
        if a and a.hr_zones and len(a.hr_zones) >= 5:
            floors = tuple(float(x) for x in a.hr_zones[:5])
        else:
            floors = tuple(round(hr_max * p) for p in (0.5, 0.6, 0.7, 0.8, 0.9))
        sex = "female" if a and (a.gender or "").upper().startswith("F") else "male"
        ftp_w = float(a.ftp_w) if a and a.ftp_w else _estimated_cp_ftp(session)
        latest_wt = session.scalar(
            select(m.BodyComposition.weight_kg)
            .where(m.BodyComposition.weight_kg.is_not(None), m.BodyComposition.weight_kg > 25)
            .order_by(m.BodyComposition.measured_at.desc())
            .limit(1)
        )
        weight_kg = (
            float(latest_wt) if latest_wt else (float(a.weight_kg) if a and a.weight_kg else None)
        )
        return cls(
            hr_rest=hr_rest,
            hr_max=max(hr_max, hr_rest + 20),
            hr_floors=floors,
            ftp_w=ftp_w,
            sex=sex,
            weight_kg=weight_kg,
        )


def _estimated_cp_ftp(session: Session) -> float | None:
    """Fallback threshold (W) from modeled CP (or 95% of 20-min MMP) when athlete.ftp_w is unset."""
    mmp_rows = session.execute(
        select(m.ActivityBestEffort.duration_s, func.max(m.ActivityBestEffort.value))
        .join(m.Activity, m.Activity.activity_id == m.ActivityBestEffort.activity_id)
        .where(
            m.Activity.sport_group == "ride",
            m.Activity.exclude_power.is_(False),
            m.ActivityBestEffort.metric == "power",
            m.ActivityBestEffort.duration_s.between(120, 1200),
        )
        .group_by(m.ActivityBestEffort.duration_s)
    ).all()
    mmp = {int(d): float(v) for d, v in mmp_rows if v is not None}
    fit = cycling.fit_cp_wprime(mmp)
    if fit is not None:
        return fit.cp_w
    if 1200 in mmp and mmp[1200] > 50:
        return round(mmp[1200] * 0.95, 1)
    return None


@dataclass
class PipelineReport:
    activities: int = 0
    daily_rows: int = 0
    rows: dict[str, int] = field(default_factory=dict)

    def add(self, table: str, n: int) -> None:
        self.rows[table] = self.rows.get(table, 0) + n


def _samples(session: Session, activity_id: int) -> dict[str, FloatArray]:
    cols = [getattr(m.ActivitySample, c) for c in _SAMPLE_COLS]
    rows = session.execute(
        select(*cols)
        .where(m.ActivitySample.activity_id == activity_id)
        .order_by(m.ActivitySample.t_s)
    ).all()
    if not rows:
        return {}
    arr = np.array([[np.nan if v is None else v for v in r] for r in rows], dtype=np.float64)
    return {name: arr[:, i] for i, name in enumerate(_SAMPLE_COLS)}


def _has(a: FloatArray, min_count: int = 10) -> bool:
    return int(np.isfinite(a).sum()) >= min_count


def _dt(t: FloatArray) -> FloatArray:
    """Seconds each sample represents (time to the next sample, capped for pauses)."""
    if len(t) < 2:
        return np.ones_like(t)
    d = np.diff(t, append=t[-1] + 1)
    return np.clip(np.nan_to_num(d, nan=1.0), 0, 10)


def _best_efforts(
    aid: int,
    s: dict[str, FloatArray],
    group: str,
    p: AthleteParams,
    *,
    exclude_power: bool = False,
    exclude_hr: bool = False,
    exclude_speed: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    metrics: list[tuple[str, FloatArray]] = []
    hr_cap = min(220.0, p.hr_max + 5.0)
    if not exclude_hr and _has(s["hr"]):
        cleaned_hr = curves.clean_hr(s["hr"], max_bpm=hr_cap)
        if _has(cleaned_hr):
            metrics.append(("hr", cleaned_hr))
    if not exclude_speed and group in DISTANCE_GROUPS and _has(s["speed_mps"]):
        cleaned_speed = curves.clean_speed(s["speed_mps"], sport_group=group)
        if _has(cleaned_speed):
            metrics.append(("speed", cleaned_speed))
    if not exclude_power and _has(s["power_w"]) and np.nanmax(s["power_w"]) > 0:
        cleaned_power = curves.clean_power(s["power_w"])
        if _has(cleaned_power) and np.nanmax(cleaned_power) > 0:
            metrics.append(("power", cleaned_power))
    for name, values in metrics:
        resampled = curves.resample_1hz(s["t_s"], values)
        for duration, value in curves.mean_max(resampled).items():
            if math.isfinite(value):
                out.append(
                    {"activity_id": aid, "metric": name, "duration_s": duration, "value": value}
                )
    return out


def _track(lat: FloatArray, lon: FloatArray) -> dict[str, Any] | None:
    ok = np.isfinite(lat) & np.isfinite(lon)
    if ok.sum() < 2:
        return None
    la, lo = lat[ok], lon[ok]
    eps = 5.0
    idx = geo.simplify_track(la, lo, eps)
    while len(idx) > TRACK_MAX_POINTS:
        eps *= 1.6
        idx = geo.simplify_track(la, lo, eps)
    points = [[round(float(la[i]), 5), round(float(lo[i]), 5)] for i in idx]
    return {
        "points": points,
        "min_lat": float(la.min()),
        "max_lat": float(la.max()),
        "min_lon": float(lo.min()),
        "max_lon": float(lo.max()),
    }


def _splits(
    aid: int,
    s: dict[str, FloatArray],
    *,
    cleaned_hr: FloatArray | None = None,
    cleaned_power: FloatArray | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    extras = {
        "hr": cleaned_hr
        if cleaned_hr is not None and cleaned_hr.size == s["t_s"].size
        else s["hr"],
        "cadence": s["cadence"],
        "power": (
            cleaned_power
            if cleaned_power is not None and cleaned_power.size == s["t_s"].size
            else s["power_w"]
        ),
    }
    for unit, length in (("km", 1000.0), ("mi", 1609.344)):
        for sp in series.even_splits(s["t_s"], s["distance_m"], length, extras, s["altitude_m"]):
            out.append(
                {
                    "activity_id": aid,
                    "unit": unit,
                    "split_index": sp.index,
                    "distance_m": sp.distance_m,
                    "duration_s": sp.duration_s,
                    "avg_hr": sp.averages.get("hr"),
                    "avg_cadence": sp.averages.get("cadence"),
                    "avg_power_w": sp.averages.get("power"),
                    "elevation_gain_m": sp.elevation_gain_m,
                    "elevation_loss_m": sp.elevation_loss_m,
                }
            )
    return out


def _zones(
    session: Session,
    aid: int,
    s: dict[str, FloatArray],
    p: AthleteParams,
    group: str,
    *,
    exclude_power: bool = False,
    exclude_hr: bool = False,
) -> list[dict[str, Any]]:
    existing = set(
        session.scalars(select(m.ActivityZone.kind).where(m.ActivityZone.activity_id == aid))
    )
    rows: list[dict[str, Any]] = []
    dt = _dt(s["t_s"])
    if not exclude_hr and "hr" not in existing and _has(s["hr"]):
        cleaned_hr = curves.clean_hr(s["hr"], max_bpm=min(220.0, p.hr_max + 5.0))
        if _has(cleaned_hr):
            secs = physio.hr_zone_seconds(cleaned_hr, dt, p.hr_floors)
            secs[1] += secs[0]  # time below zone 1 counts as zone 1 (Garmin shows 5 zones)
            for zone, (sec, low) in enumerate(zip(secs[1:], p.hr_floors, strict=True), start=1):
                rows.append(
                    {
                        "activity_id": aid,
                        "kind": "hr",
                        "zone": zone,
                        "seconds": sec,
                        "low_value": low,
                    }
                )
    if (
        not exclude_power
        and "power" not in existing
        and p.ftp_w
        and group == "ride"
        and _has(s["power_w"])
    ):
        cleaned_power = curves.clean_power(s["power_w"])
        if _has(cleaned_power):
            floors = [p.ftp_w * f for f in (0.0001, 0.55, 0.75, 0.90, 1.05, 1.20, 1.50)]
            secs = physio.hr_zone_seconds(cleaned_power, dt, floors)
            for zone, (sec, low) in enumerate(zip(secs[1:], floors, strict=True), start=1):
                rows.append(
                    {
                        "activity_id": aid,
                        "kind": "power",
                        "zone": zone,
                        "seconds": sec,
                        "low_value": round(low),
                    }
                )
    return rows


def _power_summary(
    activity: m.Activity, s: dict[str, FloatArray], p: AthleteParams
) -> dict[str, Any]:
    if activity.exclude_power or not _has(s["power_w"]) or np.nanmax(s["power_w"]) <= 0:
        return {
            "best_300s_after_1500kj_w": None,
            "best_1200s_after_1500kj_w": None,
            "best_300s_after_2000kj_w": None,
            "best_1200s_after_2000kj_w": None,
        }
    cleaned = curves.clean_power(s["power_w"])
    if not _has(cleaned):
        return {
            "best_300s_after_1500kj_w": None,
            "best_1200s_after_1500kj_w": None,
            "best_300s_after_2000kj_w": None,
            "best_1200s_after_2000kj_w": None,
        }
    p1hz = curves.resample_1hz(s["t_s"], cleaned)
    if p.weight_kg and p.weight_kg > 25.0:
        dur_map = {
            sp.after_kj: sp
            for sp in cycling.durability_splits(
                p1hz, weight_kg=p.weight_kg, thresholds_kj_per_kg=(20, 30)
            )
        }
        s1500 = dur_map.get(20)
        s2000 = dur_map.get(30)
    else:
        dur_map = {
            sp.after_kj: sp for sp in cycling.durability_splits(p1hz, thresholds_kj=(1500, 2250))
        }
        s1500 = dur_map.get(1500)
        s2000 = dur_map.get(2250)
    out: dict[str, Any] = {
        "best_300s_after_1500kj_w": s1500.best_300s_w if s1500 else None,
        "best_1200s_after_1500kj_w": s1500.best_1200s_w if s1500 else None,
        "best_300s_after_2000kj_w": s2000.best_300s_w if s2000 else None,
        "best_1200s_after_2000kj_w": s2000.best_1200s_w if s2000 else None,
    }
    np_w = physio.normalized_power(p1hz)
    if np_w is None:
        return out
    if activity.normalized_power_w is None:
        out["normalized_power_w"] = round(np_w, 1)
    if p.ftp_w:
        if activity.intensity_factor is None:
            ifc = physio.intensity_factor(np_w, p.ftp_w)
            if ifc is not None:
                out["intensity_factor"] = round(ifc, 3)
        if activity.training_stress_score is None:
            dur = activity.moving_s or activity.duration_s or float(p1hz.size)
            tss = physio.training_stress_score(dur, np_w, p.ftp_w)
            if tss is not None:
                out["training_stress_score"] = round(tss, 1)
    return out


def _efficiency_summary(
    activity: m.Activity, s: dict[str, FloatArray], cleaned_hr: FloatArray
) -> dict[str, Any]:
    group = activity.sport_group
    if group not in {"run", "ride"}:
        return {}
    if (
        activity.exclude_hr
        or (group == "ride" and activity.exclude_power)
        or (group == "run" and activity.exclude_speed)
    ):
        return {"efficiency_factor": None, "aerobic_decoupling_pct": None}
    output = (
        curves.clean_power(s["power_w"])
        if group == "ride"
        else curves.clean_speed(s["speed_mps"], sport_group=group) * 60
    )
    if not _has(cleaned_hr) or not _has(output):
        return {}
    ef = physio.efficiency_factor(output, cleaned_hr)
    dec = physio.aerobic_decoupling(output, cleaned_hr)
    return {
        "efficiency_factor": round(ef, 3) if ef is not None else None,
        "aerobic_decoupling_pct": round(dec, 2) if dec is not None else None,
    }


def process_activity(
    session: Session, activity: m.Activity, p: AthleteParams, report: PipelineReport
) -> None:
    aid = activity.activity_id
    s = _samples(session, aid)
    for table in (
        m.ActivityBestEffort,
        m.ActivityBestDistance,
        m.ActivityTrack,
        m.ActivityTile,
        m.ActivitySplit,
    ):
        session.execute(delete(table).where(table.activity_id == aid))
    session.execute(
        delete(m.ActivityZone).where(
            m.ActivityZone.activity_id == aid, m.ActivityZone.kind == "power"
        )
    )
    values: dict[str, Any] = {"analytics_version": ANALYTICS_VERSION}
    group = activity.sport_group
    ex_power = bool(activity.exclude_power)
    ex_hr = bool(activity.exclude_hr)
    ex_speed = bool(activity.exclude_speed)
    if s:
        rows: dict[type[Any], list[dict[str, Any]]] = {
            m.ActivityBestEffort: _best_efforts(
                aid,
                s,
                group,
                p,
                exclude_power=ex_power,
                exclude_hr=ex_hr,
                exclude_speed=ex_speed,
            ),
            m.ActivityZone: _zones(
                session, aid, s, p, group, exclude_power=ex_power, exclude_hr=ex_hr
            ),
        }
        cleaned_hr = (
            curves.clean_hr(s["hr"], max_bpm=min(220.0, p.hr_max + 5.0))
            if not ex_hr and _has(s["hr"])
            else np.empty(0, dtype=np.float64)
        )
        cleaned_power = (
            curves.clean_power(s["power_w"])
            if not ex_power and _has(s["power_w"])
            else np.empty(0, dtype=np.float64)
        )
        if not ex_hr and _has(cleaned_hr):
            values["trimp"] = round(
                physio.trimp_banister(cleaned_hr, _dt(s["t_s"]), p.hr_rest, p.hr_max, p.sex), 1
            )
        elif ex_hr:
            values["trimp"] = None
        values.update(_power_summary(activity, s, p))
        values.update(_efficiency_summary(activity, s, cleaned_hr))
        if group in DISTANCE_GROUPS and _has(s["distance_m"]) and np.nanmax(s["distance_m"]) > 500:
            rows[m.ActivitySplit] = _splits(
                aid,
                s,
                cleaned_hr=cleaned_hr if _has(cleaned_hr) else None,
                cleaned_power=cleaned_power if _has(cleaned_power) else None,
            )
        if not ex_speed and group == "run" and _has(s["distance_m"]):
            rows[m.ActivityBestDistance] = [
                {"activity_id": aid, "distance_m": d, "seconds": secs}
                for d, secs in curves.best_distance_times(s["t_s"], s["distance_m"]).items()
            ]
        track = _track(s["lat"], s["lon"])
        if track:
            rows[m.ActivityTrack] = [{"activity_id": aid, **track}]
            tiles = geo.tiles_for_track(s["lat"], s["lon"], TILE_ZOOM)
            rows[m.ActivityTile] = [
                {"activity_id": aid, "zoom": TILE_ZOOM, "x": x, "y": y} for x, y in sorted(tiles)
            ]
        for table, table_rows in rows.items():
            if table_rows:
                session.execute(insert(table), table_rows)
                report.add(table.__tablename__, len(table_rows))
    session.execute(update(m.Activity).where(m.Activity.activity_id == aid).values(**values))
    report.activities += 1


def refresh_daily_load(session: Session, p: AthleteParams, today: date) -> int:
    """Rebuild daily_load from the first activity day to today (rest days count as 0)."""
    rows = session.execute(
        select(
            func.date(m.Activity.start_time_local),
            func.coalesce(func.sum(func.coalesce(m.Activity.training_load, m.Activity.trimp)), 0),
            func.coalesce(func.sum(m.Activity.trimp), 0),
            func.count(),
        ).group_by(func.date(m.Activity.start_time_local))
    ).all()
    session.execute(delete(m.DailyLoad))
    if not rows:
        return 0
    by_day = {r[0]: (float(r[1]), float(r[2]), int(r[3])) for r in rows}
    first = min(by_day)
    last = max([*by_day, today])
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    loads = np.array([by_day.get(d, (0.0, 0.0, 0))[0] for d in days])
    ctl, atl, tsb = load.pmc(loads)
    ratio = load.acwr(loads)
    mono, strain = load.monotony_strain(loads)

    def fin(v: float) -> float | None:
        return None if not math.isfinite(v) else round(v, 3)

    session.execute(
        insert(m.DailyLoad),
        [
            {
                "day": d,
                "load": round(float(loads[i]), 1),
                "trimp": round(by_day.get(d, (0.0, 0.0, 0))[1], 1),
                "activities": by_day.get(d, (0.0, 0.0, 0))[2],
                "ctl": round(float(ctl[i]), 2),
                "atl": round(float(atl[i]), 2),
                "tsb": round(float(tsb[i]), 2),
                "acwr": fin(float(ratio[i])),
                "monotony": fin(float(mono[i])),
                "strain": fin(float(strain[i])),
            }
            for i, d in enumerate(days)
        ],
    )
    return len(days)


def run(
    session: Session,
    *,
    activity_ids: Sequence[int] | None = None,
    force: bool = False,
    today: date,
) -> PipelineReport:
    """Process pending (or the given / all, when forced) activities, then rebuild daily load.

    ``today`` (the athlete's, see garminizer.athlete) is the last day of the load series.
    """
    p = AthleteParams.from_db(session)
    report = PipelineReport()
    query = select(m.Activity).order_by(m.Activity.start_time_utc)
    if activity_ids is not None:
        query = query.where(m.Activity.activity_id.in_(list(activity_ids)))
    elif not force:
        query = query.where(m.Activity.analytics_version < ANALYTICS_VERSION)
    for activity in _iter(session, query):
        process_activity(session, activity, p, report)
    report.daily_rows = refresh_daily_load(session, p, today)
    return report


def _iter(session: Session, query: Any) -> Iterable[m.Activity]:
    return list(session.scalars(query))
