"""Training: daily load (CTL/ATL/TSB), Garmin training status, volume, intensity, effects."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Query

from garminizer.analytics import load as load_math
from garminizer.api.activity_sql import ActivityFilterDep, sport_only
from garminizer.api.deps import RangeDep, SessionDep, SportDep, rows
from garminizer.api.schemas import Model

router = APIRouter(prefix="/api/training", tags=["training"])

Period = Literal["week", "month"]
LoadSource = Literal["auto", "power", "power_first"]
PeriodQuery = Annotated[Period, Query(description="Bucket size (ISO week or calendar month)")]
LoadSourceQuery = Annotated[
    LoadSource,
    Query(
        description=(
            "Training load source: auto (Garmin load / TRIMP), power (power TSS only), "
            "or power_first (power TSS with Garmin/TRIMP fallback)."
        )
    ),
]
VOLUME_VIEWS: dict[str, tuple[str, str]] = {
    "week": ("garmin.weekly_volume", "week"),
    "month": ("garmin.monthly_volume", "month"),
}


class TrainingLoadPoint(Model):
    day: date
    load: float
    trimp: float
    activities: int
    ctl: float
    atl: float
    tsb: float
    acwr: float | None
    monotony: float | None
    strain: float | None


class TrainingStatusPoint(Model):
    day: date
    status: str | None
    acute_load: float | None
    chronic_load: float | None
    acwr: float | None
    acwr_status: str | None
    load_low_aerobic: float | None
    load_high_aerobic: float | None
    load_anaerobic: float | None
    target_low_aerobic_min: float | None
    target_low_aerobic_max: float | None
    target_high_aerobic_min: float | None
    target_high_aerobic_max: float | None
    target_anaerobic_min: float | None
    target_anaerobic_max: float | None
    load_balance_feedback: str | None
    heat_acclimation_pct: float | None
    altitude_acclimation_m: float | None


class TrainingVolumePoint(Model):
    period_start: date
    sport_group: str
    activities: int
    distance_m: float | None
    duration_s: float | None
    moving_s: float | None
    elevation_gain_m: float | None
    training_load: float | None
    calories: float | None


class TrainingIntensityPoint(Model):
    period_start: date
    zone_1_s: float
    zone_2_s: float
    zone_3_s: float
    zone_4_s: float
    zone_5_s: float
    total_s: float


class PowerLoadPoint(Model):
    period_start: date
    rides: int
    work_kj: float
    tss: float
    moderate_s: float
    heavy_s: float
    severe_s: float
    hrv_avg_ms: float | None


class TrainingEffectActivity(Model):
    activity_id: int
    day: date
    name: str | None
    sport_group: str
    aerobic_te: float | None
    anaerobic_te: float | None
    training_effect_label: str | None
    training_load: float | None


class TrainingEffectLabel(Model):
    label: str
    activities: int


class TrainingEffects(Model):
    activities: list[TrainingEffectActivity]
    labels: list[TrainingEffectLabel]


def _compute_load_series(
    session: SessionDep, rng: RangeDep, source: Literal["power", "power_first"]
) -> list[TrainingLoadPoint]:
    if source == "power":
        load_expr = "CASE WHEN NOT exclude_power THEN training_stress_score END"
        having = "COALESCE(SUM(CASE WHEN NOT exclude_power THEN training_stress_score END), 0) > 0"
    else:
        load_expr = (
            "COALESCE("
            "CASE WHEN NOT exclude_power THEN training_stress_score END, "
            "CASE WHEN NOT exclude_hr THEN COALESCE(training_load, trimp) END)"
        )
        having = "TRUE"
    data = rows(
        session,
        f"""
        SELECT start_time_local::date AS day,
               COALESCE(SUM({load_expr}), 0)::double precision AS load,
               COALESCE(SUM(CASE WHEN NOT exclude_hr THEN trimp END), 0)::double precision AS trimp,
               COUNT(*)::int AS activities
        FROM garmin.activity
        WHERE start_time_local::date <= :end
        GROUP BY start_time_local::date
        HAVING {having}
        ORDER BY day
        """,  # noqa: S608 - fixed SQL expressions
        end=rng.end,
    )
    if not data:
        return []
    by_day = {r["day"]: (float(r["load"]), float(r["trimp"]), int(r["activities"])) for r in data}
    first = min(by_day)
    last = max([*by_day, rng.end])
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    loads = np.array([by_day.get(d, (0.0, 0.0, 0))[0] for d in days], dtype=np.float64)
    ctl, atl, tsb = load_math.pmc(loads)
    ratio = load_math.acwr(loads)
    mono, strain = load_math.monotony_strain(loads)

    def fin(v: float) -> float | None:
        return None if not math.isfinite(v) else round(v, 3)

    out: list[TrainingLoadPoint] = []
    for i, d in enumerate(days):
        if rng.start <= d <= rng.end:
            _, trimp_v, acts = by_day.get(d, (0.0, 0.0, 0))
            out.append(
                TrainingLoadPoint(
                    day=d,
                    load=round(float(loads[i]), 1),
                    trimp=round(trimp_v, 1),
                    activities=acts,
                    ctl=round(float(ctl[i]), 2),
                    atl=round(float(atl[i]), 2),
                    tsb=round(float(tsb[i]), 2),
                    acwr=fin(float(ratio[i])),
                    monotony=fin(float(mono[i])),
                    strain=fin(float(strain[i])),
                )
            )
    return out


@router.get("/load", response_model=list[TrainingLoadPoint])
def training_load(
    session: SessionDep, rng: RangeDep, source: LoadSourceQuery = "auto"
) -> list[TrainingLoadPoint]:
    """Daily load with fitness (CTL), fatigue (ATL), form (TSB), ACWR, monotony and strain."""
    if source != "auto":
        return _compute_load_series(session, rng, source)
    data = rows(
        session,
        """
        SELECT day, load, trimp, activities, ctl, atl, tsb, acwr, monotony, strain
        FROM garmin.daily_load WHERE day BETWEEN :start AND :end ORDER BY day
        """,
        **rng.params(),
    )
    return [TrainingLoadPoint(**r) for r in data]


@router.get("/status", response_model=list[TrainingStatusPoint])
def training_status(session: SessionDep, rng: RangeDep) -> list[TrainingStatusPoint]:
    """Garmin training status, acute/chronic load and load balance per day."""
    data = rows(
        session,
        "SELECT * FROM garmin.training_status WHERE day BETWEEN :start AND :end ORDER BY day",
        **rng.params(),
    )
    return [TrainingStatusPoint(**r) for r in data]


@router.get("/volume", response_model=list[TrainingVolumePoint])
def training_volume(
    session: SessionDep, rng: RangeDep, sport: SportDep, period: PeriodQuery = "week"
) -> list[TrainingVolumePoint]:
    """Volume per week/month and sport group.

    Every period that overlaps the range is returned with its full totals (a range starting
    mid-week includes that whole week).
    """
    view, column = VOLUME_VIEWS[period]
    sport_sql, sport_params = sport_only(sport, "")
    params: dict[str, Any] = {**rng.params(), "period": period, **sport_params}
    where = f"{column} >= date_trunc(:period, CAST(:start AS timestamp))::date AND {column} <= :end"
    where += sport_sql
    data = rows(
        session,
        f"""
        SELECT {column} AS period_start, sport_group, activities, distance_m, duration_s,
               moving_s, elevation_gain_m, training_load, calories
        FROM {view} WHERE {where} ORDER BY {column}, sport_group
        """,  # noqa: S608 - view/column come from a whitelist
        **params,
    )
    return [TrainingVolumePoint(**r) for r in data]


@router.get("/power-load", response_model=list[PowerLoadPoint])
def training_power_load(
    session: SessionDep, rng: RangeDep, period: PeriodQuery = "week"
) -> list[PowerLoadPoint]:
    """Multi-channel power load per week/month: kJ work, TSS, 3-domain hours, overnight HRV."""
    data = rows(
        session,
        """
        WITH acts AS (
            SELECT date_trunc(:period, a.start_time_local)::date AS period_start,
                   COUNT(*)::int AS rides,
                   COALESCE(
                     SUM(
                       CASE WHEN NOT a.exclude_power AND a.avg_power_w > 0
                            THEN a.avg_power_w * COALESCE(a.moving_s, a.duration_s, 0) / 1000.0
                       END
                     ), 0
                   )::double precision AS work_kj,
                   COALESCE(
                     SUM(CASE WHEN NOT a.exclude_power THEN a.training_stress_score END), 0
                   )::double precision AS tss
            FROM garmin.activity a
            WHERE a.start_time_local >= date_trunc(:period, CAST(:start AS timestamp))
              AND a.start_time_local < :end_excl
              AND a.sport_group = 'ride'
            GROUP BY 1
        ),
        pzones AS (
            SELECT date_trunc(:period, a.start_time_local)::date AS period_start,
                   COALESCE(
                     SUM(CASE WHEN z.zone IN (1, 2) THEN z.seconds END), 0
                   )::double precision AS moderate_s,
                   COALESCE(
                     SUM(CASE WHEN z.zone IN (3, 4) THEN z.seconds END), 0
                   )::double precision AS heavy_s,
                   COALESCE(
                     SUM(CASE WHEN z.zone >= 5 THEN z.seconds END), 0
                   )::double precision AS severe_s
            FROM garmin.activity a
            JOIN garmin.activity_zone z ON z.activity_id = a.activity_id AND z.kind = 'power'
            WHERE a.start_time_local >= date_trunc(:period, CAST(:start AS timestamp))
              AND a.start_time_local < :end_excl
              AND a.sport_group = 'ride'
              AND NOT a.exclude_power
            GROUP BY 1
        ),
        hrvs AS (
            SELECT date_trunc(:period, CAST(day AS timestamp))::date AS period_start,
                   AVG(last_night_avg_ms)::double precision AS hrv_avg_ms
            FROM garmin.hrv_daily
            WHERE day >= date_trunc(:period, CAST(:start AS timestamp))::date
              AND day <= :end
              AND last_night_avg_ms IS NOT NULL
            GROUP BY 1
        )
        SELECT a.period_start, a.rides,
               round(a.work_kj::numeric, 0)::double precision AS work_kj,
               round(a.tss::numeric, 1)::double precision AS tss,
               COALESCE(z.moderate_s, 0)::double precision AS moderate_s,
               COALESCE(z.heavy_s, 0)::double precision AS heavy_s,
               COALESCE(z.severe_s, 0)::double precision AS severe_s,
               CASE WHEN h.hrv_avg_ms IS NOT NULL
                    THEN round(h.hrv_avg_ms::numeric, 1)::double precision END AS hrv_avg_ms
        FROM acts a
        LEFT JOIN pzones z USING (period_start)
        LEFT JOIN hrvs h USING (period_start)
        ORDER BY a.period_start
        """,
        period=period,
        **rng.params(),
    )
    return [PowerLoadPoint(**r) for r in data]


@router.get("/intensity", response_model=list[TrainingIntensityPoint])
def training_intensity(
    session: SessionDep, rng: RangeDep, sport: SportDep, period: PeriodQuery = "week"
) -> list[TrainingIntensityPoint]:
    """Time in heart-rate zones 1-5 per week/month (activity local start date).

    Periods are selected like in /volume: every period overlapping the range, full totals.
    """
    sport_sql, sport_params = sport_only(sport)
    params: dict[str, Any] = {**rng.params(), "period": period, **sport_params}
    where = "z.kind = 'hr'" + sport_sql
    data = rows(
        session,
        f"""
        SELECT p.period_start,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone = 1), 0) AS zone_1_s,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone = 2), 0) AS zone_2_s,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone = 3), 0) AS zone_3_s,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone = 4), 0) AS zone_4_s,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone = 5), 0) AS zone_5_s,
               coalesce(sum(p.seconds) FILTER (WHERE p.zone BETWEEN 1 AND 5), 0) AS total_s
        FROM (
            SELECT date_trunc(:period, a.start_time_local)::date AS period_start,
                   z.zone, z.seconds
            FROM garmin.activity_zone z JOIN garmin.activity a USING (activity_id)
            WHERE {where}
              AND a.start_time_local >= date_trunc(:period, CAST(:start AS timestamp))
              AND a.start_time_local < date_trunc(:period, CAST(:end AS timestamp))
                                       + CAST('1 ' || :period AS interval)
        ) p
        GROUP BY p.period_start ORDER BY p.period_start
        """,  # noqa: S608 - only fixed SQL fragments are interpolated
        **params,
    )
    return [TrainingIntensityPoint(**r) for r in data]


@router.get("/effects", response_model=TrainingEffects)
def training_effects(session: SessionDep, flt: ActivityFilterDep) -> TrainingEffects:
    """Aerobic/anaerobic training effect of every activity in the range, and label counts."""
    where, params = flt.sql("")
    where += " AND (aerobic_te IS NOT NULL OR anaerobic_te IS NOT NULL)"
    data = rows(
        session,
        f"""
        SELECT activity_id, start_time_local::date AS day, name, sport_group, aerobic_te,
               anaerobic_te, training_effect_label, training_load
        FROM garmin.activity WHERE {where} ORDER BY start_time_local, activity_id
        """,  # noqa: S608 - only fixed SQL fragments are interpolated
        **params,
    )
    activities = [TrainingEffectActivity(**r) for r in data]
    counts: dict[str, int] = {}
    for a in activities:
        if a.training_effect_label:
            counts[a.training_effect_label] = counts.get(a.training_effect_label, 0) + 1
    labels = [
        TrainingEffectLabel(label=k, activities=v)
        for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return TrainingEffects(activities=activities, labels=labels)
