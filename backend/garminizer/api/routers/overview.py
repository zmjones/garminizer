"""Overview: one day's snapshot (readiness, sleep, recovery, load) plus recent training."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import AfterValidator, Field
from sqlalchemy.orm import Session

from garminizer.analytics.cycling import estimate_cycling_vo2max, fit_cp_wprime
from garminizer.analytics.stats import streaks
from garminizer.api.activity_sql import SUMMARY_COLUMNS, moving_time
from garminizer.api.deps import ClockDep, SessionDep, data_bounds, one, rows
from garminizer.api.schemas import ActivitySummary, Model

router = APIRouter(prefix="/api/overview", tags=["overview"])

INTENSITY_GOAL_MIN = 150  # WHO weekly recommendation, used when Garmin has no goal
RECENT_ACTIVITIES = 6
# Floats rounded to 0.1 (averages and sums of REAL columns carry binary noise).
R1 = Annotated[float, AfterValidator(lambda v: round(v, 1))]


class OverviewReadiness(Model):
    score: int | None
    level: str | None
    sleep_score_factor: int | None
    hrv_factor: int | None
    recovery_time_min: int | None
    acwr_factor: int | None


class OverviewSleep(Model):
    score: int | None
    quality: str | None
    duration_s: int | None
    deep_s: int | None
    light_s: int | None
    rem_s: int | None
    awake_s: int | None
    start_utc: datetime | None
    end_utc: datetime | None


class OverviewHrv(Model):
    last_night_avg_ms: float | None
    weekly_avg_ms: float | None
    baseline_balanced_low_ms: float | None
    baseline_balanced_upper_ms: float | None
    status: str | None


class OverviewRestingHr(Model):
    value: int | None
    avg_7d: R1 | None
    avg_30d: R1 | None


class OverviewBodyBatteryPoint(Model):
    ts: datetime
    value: int


class OverviewBodyBattery(Model):
    at_wake: int | None
    high: int | None
    low: int | None
    latest: int | None
    series: list[OverviewBodyBatteryPoint]


class OverviewStress(Model):
    avg: int | None
    max: int | None


class OverviewSteps(Model):
    value: int | None
    goal: int | None
    avg_7d: R1 | None


class OverviewIntensityMinutes(Model):
    """Moderate minutes + 2 x vigorous minutes from Monday through the day."""

    week_total: int
    goal: int


class OverviewTrainingStatus(Model):
    status: str | None
    acwr: float | None
    acwr_status: str | None
    acute_load: float | None
    chronic_load: float | None
    load_low_aerobic: float | None
    load_high_aerobic: float | None
    load_anaerobic: float | None


class OverviewFitness(Model):
    ctl: float | None
    atl: float | None
    tsb: float | None
    ctl_delta_28d: R1 | None


class OverviewVo2max(Model):
    running: float | None
    delta_30d: float | None
    cycling: float | None = None
    cycling_delta_30d: float | None = None


class OverviewPowerLoadFocus(Model):
    """Power-based 4-week cycling load & 3-domain intensity distribution (HR-independent)."""

    rides_28d: int
    work_kj_28d: float
    tss_7d: float
    tss_28d_weekly_avg: float
    load_ratio: float | None
    moderate_s: float
    heavy_s: float
    severe_s: float


class OverviewCyclingPerformance(Model):
    cp_w: float | None
    cp_wkg: float | None
    w_prime_kj: float | None
    pred_1m_w: float | None = None
    pred_1m_wkg: float | None = None
    pred_5m_w: float | None
    pred_5m_wkg: float | None
    pred_20m_w: float | None
    pred_20m_wkg: float | None
    vo2max_power: float | None = None
    vo2max_power_delta_30d: float | None = None
    weight_kg: float | None


class OverviewRacePredictions(Model):
    time_5k_s: float | None
    time_10k_s: float | None
    time_half_s: float | None
    time_marathon_s: float | None


class OverviewSportWeek(Model):
    sport_group: str
    activities: int
    distance_m: R1 | None
    duration_s: R1 | None = Field(description="Moving time (elapsed when an activity has none)")


class OverviewWeek(Model):
    """``this_week``: Monday through the day; ``last_week``: the full week before."""

    this_week: list[OverviewSportWeek]
    last_week: list[OverviewSportWeek]


class OverviewStreak(Model):
    current: int
    longest: int


class OverviewToday(Model):
    day: date
    readiness: OverviewReadiness | None
    sleep: OverviewSleep | None
    hrv: OverviewHrv | None
    resting_hr: OverviewRestingHr
    body_battery: OverviewBodyBattery
    stress: OverviewStress
    steps: OverviewSteps
    intensity_minutes: OverviewIntensityMinutes
    training_status: OverviewTrainingStatus | None
    power_load_focus: OverviewPowerLoadFocus | None = None
    fitness: OverviewFitness
    vo2max: OverviewVo2max
    cycling_performance: OverviewCyclingPerformance | None = None
    race_predictions: OverviewRacePredictions | None
    week: OverviewWeek
    recent_activities: list[ActivitySummary]
    streak: OverviewStreak


def _daily(session: Session, day: date) -> dict[str, Any]:
    monday = day - timedelta(days=day.weekday())
    r = one(
        session,
        """
        SELECT d.resting_hr, d.body_battery_at_wake, d.body_battery_high, d.body_battery_low,
               d.avg_stress, d.max_stress, d.steps, d.step_goal, d.intensity_goal_min,
               (SELECT avg(resting_hr)::float8 FROM garmin.daily_summary
                WHERE day BETWEEN :d7 AND :day) AS rhr_7d,
               (SELECT avg(resting_hr)::float8 FROM garmin.daily_summary
                WHERE day BETWEEN :d30 AND :day) AS rhr_30d,
               (SELECT avg(steps)::float8 FROM garmin.daily_summary
                WHERE day BETWEEN :d7 AND :day) AS steps_7d,
               (SELECT sum(coalesce(moderate_intensity_min, 0)
                           + 2 * coalesce(vigorous_intensity_min, 0))
                FROM garmin.daily_summary WHERE day BETWEEN :monday AND :day) AS im_week
        FROM (SELECT 1) AS x LEFT JOIN garmin.daily_summary d ON d.day = :day
        """,
        day=day,
        d7=day - timedelta(days=6),
        d30=day - timedelta(days=29),
        monday=monday,
    )
    return r or {}


def _vo2max(session: Session, day: date) -> OverviewVo2max:
    """Latest cycling & running VO2max (merging max_metric and activity readings) + 30d deltas."""
    d30 = day - timedelta(days=30)
    r = one(
        session,
        """
        WITH run_v AS (
          SELECT day, vo2max_running AS v FROM garmin.max_metric WHERE vo2max_running IS NOT NULL
          UNION ALL
          SELECT start_time_local::date AS day, vo2max AS v FROM garmin.activity
          WHERE sport_group = 'run' AND vo2max IS NOT NULL
        ),
        cyc_v AS (
          SELECT day, vo2max_cycling AS v FROM garmin.max_metric WHERE vo2max_cycling IS NOT NULL
          UNION ALL
          SELECT start_time_local::date AS day, vo2max AS v FROM garmin.activity
          WHERE sport_group = 'ride' AND vo2max IS NOT NULL
        )
        SELECT (SELECT v FROM run_v WHERE day <= :day ORDER BY day DESC LIMIT 1) AS run_now,
               (SELECT v FROM run_v WHERE day <= :d30 ORDER BY day DESC LIMIT 1) AS run_before,
               (SELECT v FROM cyc_v WHERE day <= :day ORDER BY day DESC LIMIT 1) AS cyc_now,
               (SELECT v FROM cyc_v WHERE day <= :d30 ORDER BY day DESC LIMIT 1) AS cyc_before
        """,
        day=day,
        d30=d30,
    )
    run_now = float(r["run_now"]) if r and r["run_now"] is not None else None
    run_before = float(r["run_before"]) if r and r["run_before"] is not None else None
    cyc_now = float(r["cyc_now"]) if r and r["cyc_now"] is not None else None
    cyc_before = float(r["cyc_before"]) if r and r["cyc_before"] is not None else None
    return OverviewVo2max(
        running=round(run_now, 1) if run_now is not None else None,
        delta_30d=(
            round(run_now - run_before, 2)
            if run_now is not None and run_before is not None
            else None
        ),
        cycling=round(cyc_now, 1) if cyc_now is not None else None,
        cycling_delta_30d=(
            round(cyc_now - cyc_before, 2)
            if cyc_now is not None and cyc_before is not None
            else None
        ),
    )


def _weight_as_of(session: Session, day: date) -> float | None:
    w_row = one(
        session,
        """
        SELECT COALESCE(
          (SELECT weight_kg FROM garmin.body_composition
           WHERE weight_kg IS NOT NULL AND measured_at::date <= :day
           ORDER BY measured_at DESC LIMIT 1),
          (SELECT weight_kg FROM garmin.body_composition
           WHERE weight_kg IS NOT NULL ORDER BY measured_at ASC LIMIT 1),
          (SELECT weight_kg FROM garmin.athlete WHERE id = 1)
        ) AS weight_kg
        """,
        day=day,
    )
    return float(w_row["weight_kg"]) if w_row and w_row.get("weight_kg") is not None else None


def _mmp_window(session: Session, day: date, window_days: int = 90) -> dict[int, float]:
    mmp_rows = rows(
        session,
        """
        SELECT b.duration_s, MAX(b.value) AS value
        FROM garmin.activity_best_effort b
        JOIN garmin.activity a ON a.activity_id = b.activity_id
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND b.metric = 'power'
          AND b.duration_s IN (
            1, 5, 15, 30, 60, 120, 180, 300, 360, 480, 600, 900, 1200, 1800, 2700, 3600
          )
          AND a.start_time_local::date BETWEEN :start AND :day
        GROUP BY b.duration_s
        """,
        start=day - timedelta(days=window_days - 1),
        day=day,
    )
    return {int(r["duration_s"]): float(r["value"]) for r in mmp_rows if r["value"] is not None}


def _cycling_performance(session: Session, day: date) -> OverviewCyclingPerformance | None:
    """90-day Morton 3P CP, W', predicted 1m/5m/20m power, and power-based VO2max as of ``day``."""
    mmp = _mmp_window(session, day, 90)
    if not mmp:
        return None
    fit = fit_cp_wprime(mmp)
    if fit is None:
        return None
    wt = _weight_as_of(session, day)
    vo2_now = estimate_cycling_vo2max(mmp, wt, fit)
    mmp_prev = _mmp_window(session, day - timedelta(days=30), 90)
    fit_prev = fit_cp_wprime(mmp_prev) if mmp_prev else None
    wt_prev = _weight_as_of(session, day - timedelta(days=30))
    vo2_prev = estimate_cycling_vo2max(mmp_prev, wt_prev, fit_prev) if mmp_prev else None

    def _wkg(w: float) -> float | None:
        return round(w / wt, 2) if wt and wt > 0 else None

    p1 = round(fit.predict_power(60), 1)
    p5 = round(fit.predict_power(300), 1)
    p20 = round(fit.predict_power(1200), 1)
    return OverviewCyclingPerformance(
        cp_w=fit.cp_w,
        cp_wkg=_wkg(fit.cp_w),
        w_prime_kj=round(fit.w_prime_j / 1000.0, 1),
        pred_1m_w=p1,
        pred_1m_wkg=_wkg(p1),
        pred_5m_w=p5,
        pred_5m_wkg=_wkg(p5),
        pred_20m_w=p20,
        pred_20m_wkg=_wkg(p20),
        vo2max_power=vo2_now,
        vo2max_power_delta_30d=(
            round(vo2_now - vo2_prev, 1) if vo2_now is not None and vo2_prev is not None else None
        ),
        weight_kg=round(wt, 1) if wt is not None else None,
    )


def _power_load_focus(session: Session, day: date) -> OverviewPowerLoadFocus | None:
    """28-day cycling power load and 3-domain intensity distribution (Moderate/Heavy/Severe)."""
    d28 = day - timedelta(days=27)
    d7 = day - timedelta(days=6)
    agg = one(
        session,
        """
        SELECT COUNT(*)::int AS rides_28d,
               COALESCE(
                 SUM(avg_power_w * COALESCE(moving_s, duration_s)) / 1000.0, 0
               )::float8 AS work_kj_28d,
               COALESCE(SUM(COALESCE(training_stress_score, 0)), 0)::float8 AS tss_28d,
               COALESCE(
                 SUM(CASE WHEN start_time_local::date >= :d7
                          THEN COALESCE(training_stress_score, 0) ELSE 0 END), 0
               )::float8 AS tss_7d
        FROM garmin.activity
        WHERE sport_group = 'ride'
          AND NOT exclude_power
          AND avg_power_w IS NOT NULL AND avg_power_w > 0
          AND start_time_local::date BETWEEN :d28 AND :day
        """,
        d28=d28,
        d7=d7,
        day=day,
    )
    if not agg or int(agg["rides_28d"] or 0) == 0:
        return None
    z = one(
        session,
        """
        SELECT COALESCE(
                 SUM(CASE WHEN z.zone IN (1, 2) THEN z.seconds ELSE 0 END), 0
               )::float8 AS moderate_s,
               COALESCE(
                 SUM(CASE WHEN z.zone IN (3, 4) THEN z.seconds ELSE 0 END), 0
               )::float8 AS heavy_s,
               COALESCE(
                 SUM(CASE WHEN z.zone >= 5 THEN z.seconds ELSE 0 END), 0
               )::float8 AS severe_s
        FROM garmin.activity_zone z
        JOIN garmin.activity a ON a.activity_id = z.activity_id
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND z.kind = 'power'
          AND a.start_time_local::date BETWEEN :d28 AND :day
        """,
        d28=d28,
        day=day,
    )
    tss_7d = float(agg["tss_7d"] or 0.0)
    tss_28d_wk = float(agg["tss_28d"] or 0.0) / 4.0
    ratio = round(tss_7d / tss_28d_wk, 2) if tss_28d_wk > 10.0 else None
    return OverviewPowerLoadFocus(
        rides_28d=int(agg["rides_28d"]),
        work_kj_28d=round(float(agg["work_kj_28d"] or 0.0), 0),
        tss_7d=round(tss_7d, 0),
        tss_28d_weekly_avg=round(tss_28d_wk, 0),
        load_ratio=ratio,
        moderate_s=round(float(z["moderate_s"] or 0.0), 0) if z else 0.0,
        heavy_s=round(float(z["heavy_s"] or 0.0), 0) if z else 0.0,
        severe_s=round(float(z["severe_s"] or 0.0), 0) if z else 0.0,
    )


def _week(session: Session, day: date) -> OverviewWeek:
    monday = day - timedelta(days=day.weekday())
    data = rows(
        session,
        f"""
        SELECT start_time_local >= :monday AS this_week, sport_group, count(*) AS activities,
               sum(distance_m) AS distance_m,
               sum({moving_time("")}) AS duration_s
        FROM garmin.activity
        WHERE start_time_local >= :last_monday AND start_time_local < :day_excl
        GROUP BY 1, 2 ORDER BY 1, count(*) DESC, sport_group
        """,  # noqa: S608 - constant SQL fragment
        monday=monday,
        last_monday=monday - timedelta(days=7),
        day_excl=day + timedelta(days=1),
    )
    return OverviewWeek(
        this_week=[OverviewSportWeek(**r) for r in data if r["this_week"]],
        last_week=[OverviewSportWeek(**r) for r in data if not r["this_week"]],
    )


@router.get("", response_model=OverviewToday)
def overview(
    session: SessionDep,
    clock: ClockDep,
    day: Annotated[
        date | None, Query(description="Day to show (default: last day with data)")
    ] = None,
) -> OverviewToday:
    if day is None:
        day = data_bounds(session)[1] or clock.today()
    p = {"day": day}
    d = _daily(session, day)
    readiness = one(
        session,
        "SELECT score, level, sleep_score_factor, hrv_factor, recovery_time_min, acwr_factor "
        "FROM garmin.training_readiness WHERE day = :day",
        **p,
    )
    sleep = one(
        session,
        "SELECT score, score_quality AS quality, duration_s, deep_s, light_s, rem_s, awake_s, "
        "start_utc, end_utc FROM garmin.sleep WHERE day = :day",
        **p,
    )
    hrv = one(
        session,
        "SELECT last_night_avg_ms, weekly_avg_ms, baseline_balanced_low_ms, "
        "baseline_balanced_upper_ms, status FROM garmin.hrv_daily WHERE day = :day",
        **p,
    )
    status = one(
        session,
        "SELECT status, acwr, acwr_status, acute_load, chronic_load, load_low_aerobic, "
        "load_high_aerobic, load_anaerobic FROM garmin.training_status WHERE day = :day",
        **p,
    )
    fitness = one(
        session,
        """
        SELECT ctl, atl, tsb,
               ctl - (SELECT ctl FROM garmin.daily_load WHERE day = :d28) AS ctl_delta_28d
        FROM garmin.daily_load WHERE day = :day
        """,
        d28=day - timedelta(days=28),
        **p,
    )
    vo2max = _vo2max(session, day)
    cycling_perf = _cycling_performance(session, day)
    power_focus = _power_load_focus(session, day)
    race = one(
        session,
        "SELECT time_5k_s, time_10k_s, time_half_s, time_marathon_s FROM garmin.race_prediction "
        "WHERE day <= :day ORDER BY day DESC LIMIT 1",
        **p,
    )
    battery = rows(
        session,
        """
        SELECT ts, level AS value FROM garmin.body_battery_sample
        WHERE ts >= (CAST(:day AS timestamp) AT TIME ZONE :tz)
          AND ts < (CAST(:next_day AS timestamp) AT TIME ZONE :tz)
        ORDER BY ts
        """,
        next_day=day + timedelta(days=1),
        tz=clock.name,
        **p,
    )
    recent = rows(
        session,
        f"SELECT {SUMMARY_COLUMNS} FROM garmin.activity a "  # noqa: S608 - constant columns
        "WHERE a.start_time_local < :day_excl ORDER BY a.start_time_utc DESC LIMIT :n",
        day_excl=day + timedelta(days=1),
        n=RECENT_ACTIVITIES,
    )
    active_days = rows(
        session,
        "SELECT DISTINCT start_time_local::date AS d FROM garmin.activity "
        "WHERE start_time_local < :day_excl",
        day_excl=day + timedelta(days=1),
    )
    current, longest, _ = streaks([r["d"] for r in active_days], today=day)
    return OverviewToday(
        day=day,
        readiness=OverviewReadiness(**readiness) if readiness else None,
        sleep=OverviewSleep(**sleep) if sleep else None,
        hrv=OverviewHrv(**hrv) if hrv else None,
        resting_hr=OverviewRestingHr(
            value=d.get("resting_hr"), avg_7d=d.get("rhr_7d"), avg_30d=d.get("rhr_30d")
        ),
        body_battery=OverviewBodyBattery(
            at_wake=d.get("body_battery_at_wake"),
            high=d.get("body_battery_high"),
            low=d.get("body_battery_low"),
            latest=battery[-1]["value"] if battery else None,
            series=[OverviewBodyBatteryPoint(**r) for r in battery],
        ),
        stress=OverviewStress(avg=d.get("avg_stress"), max=d.get("max_stress")),
        steps=OverviewSteps(
            value=d.get("steps"), goal=d.get("step_goal"), avg_7d=d.get("steps_7d")
        ),
        intensity_minutes=OverviewIntensityMinutes(
            week_total=int(d.get("im_week") or 0),
            goal=int(d.get("intensity_goal_min") or INTENSITY_GOAL_MIN),
        ),
        training_status=OverviewTrainingStatus(**status) if status else None,
        power_load_focus=power_focus,
        fitness=OverviewFitness(**fitness)
        if fitness
        else OverviewFitness(ctl=None, atl=None, tsb=None, ctl_delta_28d=None),
        vo2max=vo2max,
        cycling_performance=cycling_perf,
        race_predictions=OverviewRacePredictions(**race) if race else None,
        week=_week(session, day),
        recent_activities=[ActivitySummary(**r) for r in recent],
        streak=OverviewStreak(current=current, longest=longest),
    )
