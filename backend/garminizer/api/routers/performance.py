"""Performance: VO2max, race predictions, endurance/hill score, fitness age, efficiency."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from garminizer.analytics.cycling import estimate_cycling_vo2max, fit_cp_wprime
from garminizer.api.deps import RangeDep, SessionDep, SportDep, one, rows
from garminizer.api.schemas import Model, TimePoint

router = APIRouter(prefix="/api/performance", tags=["performance"])


class PerformanceVo2maxPoint(Model):
    day: date
    running: float | None
    cycling: float | None


class PerformanceRacePredictionPoint(Model):
    day: date
    time_5k_s: float | None
    time_10k_s: float | None
    time_half_s: float | None
    time_marathon_s: float | None


class PerformanceEndurancePoint(Model):
    day: date
    score: float | None
    classification: str | None


class PerformanceHillPoint(Model):
    day: date
    score: float | None
    endurance: float | None
    strength: float | None


class PerformanceLatest(Model):
    """Latest non-null value of every metric up to the range end (each looked up on its own)."""

    vo2max_running: float | None
    vo2max_cycling: float | None
    fitness_age: float | None
    time_5k_s: float | None
    time_10k_s: float | None
    time_half_s: float | None
    time_marathon_s: float | None
    endurance_score: float | None
    endurance_class: str | None
    hill_score: float | None


class PerformanceSeries(Model):
    vo2max: list[PerformanceVo2maxPoint]
    race_predictions: list[PerformanceRacePredictionPoint]
    endurance: list[PerformanceEndurancePoint]
    hill: list[PerformanceHillPoint]
    fitness_age: list[TimePoint]
    latest: PerformanceLatest


class PerformanceEfficiencyPoint(Model):
    activity_id: int
    day: date
    name: str | None
    sport_group: str
    efficiency_factor: float
    aerobic_decoupling_pct: float | None
    avg_hr: int | None
    avg_speed_mps: float | None
    avg_power_w: float | None
    distance_m: float | None
    duration_s: float | None


class PowerProgressionPoint(Model):
    day: date
    weight_kg: float | None
    rides: int
    work_kj: float
    cp_w: float | None
    cp_wkg: float | None
    w_prime_kj: float | None
    p5_w: float | None
    p60_w: float | None
    p300_w: float | None
    p1200_w: float | None
    p3600_w: float | None
    p5_wkg: float | None
    p60_wkg: float | None
    p300_wkg: float | None
    p1200_wkg: float | None
    p3600_wkg: float | None
    pred_60s_w: float | None = None
    pred_300s_w: float | None = None
    pred_1200s_w: float | None = None
    vo2max_power: float | None = None


class PowerProgression(Model):
    sport_group: str
    window_days: int
    step: str
    latest_weight_kg: float | None
    points: list[PowerProgressionPoint]


class DurabilityPoint(Model):
    day: date
    long_rides: int
    fresh_300s_w: float | None
    after_1500kj_300s_w: float | None
    after_2000kj_300s_w: float | None
    fresh_1200s_w: float | None
    after_1500kj_1200s_w: float | None
    after_2000kj_1200s_w: float | None
    retention_1500kj_pct: float | None
    retention_2000kj_pct: float | None


class DurabilityProgression(Model):
    window_days: int
    step: str
    points: list[DurabilityPoint]


LATEST_SQL = """
SELECT
  COALESCE(
    (SELECT vo2max_running FROM garmin.max_metric
     WHERE day <= :end AND vo2max_running IS NOT NULL ORDER BY day DESC LIMIT 1),
    (SELECT vo2max FROM garmin.activity
     WHERE start_time_local::date <= :end AND sport_group = 'run' AND vo2max IS NOT NULL
     ORDER BY start_time_local DESC LIMIT 1)
  ) AS vo2max_running,
  COALESCE(
    (SELECT vo2max_cycling FROM garmin.max_metric
     WHERE day <= :end AND vo2max_cycling IS NOT NULL ORDER BY day DESC LIMIT 1),
    (SELECT vo2max FROM garmin.activity
     WHERE start_time_local::date <= :end AND sport_group = 'ride' AND vo2max IS NOT NULL
     ORDER BY start_time_local DESC LIMIT 1)
  ) AS vo2max_cycling,
  (SELECT fitness_age FROM garmin.max_metric
   WHERE day <= :end AND fitness_age IS NOT NULL ORDER BY day DESC LIMIT 1) AS fitness_age,
  (SELECT time_5k_s FROM garmin.race_prediction
   WHERE day <= :end AND time_5k_s IS NOT NULL ORDER BY day DESC LIMIT 1) AS time_5k_s,
  (SELECT time_10k_s FROM garmin.race_prediction
   WHERE day <= :end AND time_10k_s IS NOT NULL ORDER BY day DESC LIMIT 1) AS time_10k_s,
  (SELECT time_half_s FROM garmin.race_prediction
   WHERE day <= :end AND time_half_s IS NOT NULL ORDER BY day DESC LIMIT 1) AS time_half_s,
  (SELECT time_marathon_s FROM garmin.race_prediction
   WHERE day <= :end AND time_marathon_s IS NOT NULL ORDER BY day DESC LIMIT 1) AS time_marathon_s,
  (SELECT score FROM garmin.endurance_score
   WHERE day <= :end AND score IS NOT NULL ORDER BY day DESC LIMIT 1) AS endurance_score,
  (SELECT classification FROM garmin.endurance_score
   WHERE day <= :end AND classification IS NOT NULL ORDER BY day DESC LIMIT 1) AS endurance_class,
  (SELECT score FROM garmin.hill_score
   WHERE day <= :end AND score IS NOT NULL ORDER BY day DESC LIMIT 1) AS hill_score
"""


@router.get("", response_model=PerformanceSeries)
def performance(session: SessionDep, rng: RangeDep) -> PerformanceSeries:
    """Daily performance series in the range plus the latest known values."""
    p = rng.params()
    vo2 = rows(
        session,
        """
        WITH mm AS (
            SELECT day, vo2max_running AS running, vo2max_cycling AS cycling
            FROM garmin.max_metric
            WHERE day BETWEEN :start AND :end
              AND num_nonnulls(vo2max_running, vo2max_cycling) > 0
        ),
        act_vo2 AS (
            SELECT start_time_local::date AS day,
                   AVG(CASE WHEN sport_group = 'run' THEN vo2max END)::double precision AS running,
                   AVG(CASE WHEN sport_group = 'ride' THEN vo2max END)::double precision AS cycling
            FROM garmin.activity
            WHERE start_time_local::date BETWEEN :start AND :end
              AND sport_group IN ('run', 'ride')
              AND vo2max IS NOT NULL
            GROUP BY start_time_local::date
        )
        SELECT COALESCE(mm.day, a.day) AS day,
               round(COALESCE(mm.running, a.running)::numeric, 1)::double precision AS running,
               round(COALESCE(mm.cycling, a.cycling)::numeric, 1)::double precision AS cycling
        FROM mm
        FULL OUTER JOIN act_vo2 a ON a.day = mm.day
        WHERE num_nonnulls(COALESCE(mm.running, a.running), COALESCE(mm.cycling, a.cycling)) > 0
        ORDER BY day
        """,
        **p,
    )
    races = rows(
        session,
        """
        SELECT day, time_5k_s, time_10k_s, time_half_s, time_marathon_s
        FROM garmin.race_prediction
        WHERE day BETWEEN :start AND :end
          AND num_nonnulls(time_5k_s, time_10k_s, time_half_s, time_marathon_s) > 0
        ORDER BY day
        """,
        **p,
    )
    endurance = rows(
        session,
        """
        SELECT day, score, classification FROM garmin.endurance_score
        WHERE day BETWEEN :start AND :end AND num_nonnulls(score, classification) > 0
        ORDER BY day
        """,
        **p,
    )
    hill = rows(
        session,
        """
        SELECT day, score, endurance, strength FROM garmin.hill_score
        WHERE day BETWEEN :start AND :end AND num_nonnulls(score, endurance, strength) > 0
        ORDER BY day
        """,
        **p,
    )
    age = rows(
        session,
        """
        SELECT day, fitness_age AS value FROM garmin.max_metric
        WHERE day BETWEEN :start AND :end AND fitness_age IS NOT NULL
        ORDER BY day
        """,
        **p,
    )
    latest: dict[str, Any] = one(session, LATEST_SQL, end=rng.end) or {}
    return PerformanceSeries(
        vo2max=[PerformanceVo2maxPoint(**r) for r in vo2],
        race_predictions=[PerformanceRacePredictionPoint(**r) for r in races],
        endurance=[PerformanceEndurancePoint(**r) for r in endurance],
        hill=[PerformanceHillPoint(**r) for r in hill],
        fitness_age=[TimePoint(**r) for r in age],
        latest=PerformanceLatest(**latest),
    )


@router.get("/efficiency", response_model=list[PerformanceEfficiencyPoint])
def efficiency(
    session: SessionDep, rng: RangeDep, sport: SportDep
) -> list[PerformanceEfficiencyPoint]:
    """Efficiency factor and aerobic decoupling per activity (sport defaults to run)."""
    data = rows(
        session,
        """
        SELECT activity_id, start_time_local::date AS day,
               COALESCE(strava_name, name) AS name, sport_group, efficiency_factor,
               aerobic_decoupling_pct, avg_hr, avg_speed_mps, avg_power_w, distance_m, duration_s
        FROM garmin.activity
        WHERE start_time_local >= :start AND start_time_local < :end_excl
          AND sport_group = :sport AND efficiency_factor IS NOT NULL
          AND NOT exclude_hr
          AND (:sport <> 'ride' OR NOT exclude_power)
        ORDER BY start_time_local, activity_id
        """,
        sport=sport or "run",
        **rng.params(),
    )
    return [PerformanceEfficiencyPoint(**r) for r in data]


def _step_dates(start: date, end: date, step: Literal["month", "2weeks"]) -> list[date]:
    if start > end:
        return []
    out: list[date] = []
    if step == "2weeks":
        cur = start
        while cur < end:
            out.append(cur)
            cur += timedelta(days=14)
    else:
        cur = date(start.year, start.month, 1)
        while cur <= end:
            if cur >= start:
                out.append(cur)
            cur = date(cur.year + (1 if cur.month == 12 else 0), (cur.month % 12) + 1, 1)
    if not out or out[-1] != end:
        out.append(end)
    return out


def _weight_on(
    day: date, weight_days: list[date], weight_vals: list[float], fallback: float | None
) -> float | None:
    if not weight_days:
        return fallback
    idx = bisect_right(weight_days, day) - 1
    if idx >= 0:
        return weight_vals[idx]
    return weight_vals[0]


def _wkg(watts: float | None, weight_kg: float | None) -> float | None:
    if watts is None or weight_kg is None or weight_kg <= 0:
        return None
    return round(watts / weight_kg, 2)


@router.get("/progression", response_model=PowerProgression)
def power_progression(
    session: SessionDep,
    rng: RangeDep,
    sport: SportDep,
    window_days: Annotated[int, Query(ge=7, le=365)] = 90,
    step: Annotated[Literal["month", "2weeks"], Query()] = "month",
) -> PowerProgression:
    """Rolling power progression (CP, W', 5s/1m/5m/20m/60m in W and historical W/kg) over time."""
    group = sport or "ride"
    lookback_start = rng.start - timedelta(days=window_days)
    efforts = rows(
        session,
        """
        SELECT a.start_time_local::date AS day, b.duration_s, b.value
        FROM garmin.activity a
        JOIN garmin.activity_best_effort b ON b.activity_id = a.activity_id
        WHERE a.sport_group = :sport
          AND NOT a.exclude_power
          AND b.metric = 'power'
          AND b.duration_s IN (
            1, 5, 15, 30, 60, 120, 180, 300, 360, 480, 600, 900, 1200, 1800, 2700, 3600
          )
          AND a.start_time_local::date BETWEEN :lookback AND :end
        ORDER BY day
        """,
        sport=group,
        lookback=lookback_start,
        end=rng.end,
    )
    ride_work = rows(
        session,
        """
        SELECT start_time_local::date AS day,
               COUNT(*)::int AS rides,
               COALESCE(
                 SUM(avg_power_w * COALESCE(moving_s, duration_s)) / 1000.0, 0
               )::double precision AS work_kj
        FROM garmin.activity
        WHERE sport_group = :sport
          AND NOT exclude_power
          AND avg_power_w IS NOT NULL AND avg_power_w > 0
          AND start_time_local::date BETWEEN :lookback AND :end
        GROUP BY start_time_local::date
        ORDER BY day
        """,
        sport=group,
        lookback=lookback_start,
        end=rng.end,
    )
    weights = rows(
        session,
        """
        SELECT measured_at::date AS day, AVG(weight_kg)::double precision AS weight_kg
        FROM garmin.body_composition
        WHERE weight_kg IS NOT NULL AND weight_kg > 20
        GROUP BY measured_at::date
        ORDER BY day
        """,
    )
    athlete_row = one(session, "SELECT weight_kg FROM garmin.athlete WHERE id = 1")
    fallback_w = (
        float(athlete_row["weight_kg"])
        if athlete_row and athlete_row.get("weight_kg") is not None
        else None
    )
    weight_days = [r["day"] for r in weights]
    weight_vals = [float(r["weight_kg"]) for r in weights]
    latest_weight = weight_vals[-1] if weight_vals else fallback_w

    by_day_eff: dict[date, dict[int, float]] = defaultdict(dict)
    for r in efforts:
        d_day: date = r["day"]
        dur = int(r["duration_s"])
        val = float(r["value"])
        prev = by_day_eff[d_day].get(dur)
        if prev is None or val > prev:
            by_day_eff[d_day][dur] = val
    eff_days = sorted(by_day_eff)
    work_by_day: dict[date, tuple[int, float]] = {
        r["day"]: (int(r["rides"]), float(r["work_kj"])) for r in ride_work
    }
    work_days = sorted(work_by_day)

    points: list[PowerProgressionPoint] = []
    for step_day in _step_dates(rng.start, rng.end, step):
        win_start = step_day - timedelta(days=window_days - 1)
        lo = bisect_right(eff_days, win_start - timedelta(days=1))
        hi = bisect_right(eff_days, step_day)
        best: dict[int, float] = {}
        for d in eff_days[lo:hi]:
            for dur, val in by_day_eff[d].items():
                if dur not in best or val > best[dur]:
                    best[dur] = val
        w_lo = bisect_right(work_days, win_start - timedelta(days=1))
        w_hi = bisect_right(work_days, step_day)
        rides_n = sum(work_by_day[d][0] for d in work_days[w_lo:w_hi])
        kj_sum = sum(work_by_day[d][1] for d in work_days[w_lo:w_hi])
        if not best and rides_n == 0:
            continue
        # Monotonic upper envelope so shorter durations are >= longer durations
        running = 0.0
        for dur in sorted(best, reverse=True):
            running = max(running, best[dur])
            best[dur] = round(running, 1)
        cp_fit = fit_cp_wprime(best)
        wt = _weight_on(step_day, weight_days, weight_vals, fallback_w)
        p5 = best.get(5)
        p60 = best.get(60)
        p300 = best.get(300)
        p1200 = best.get(1200)
        p3600 = best.get(3600)
        cp_w = cp_fit.cp_w if cp_fit else None
        points.append(
            PowerProgressionPoint(
                day=step_day,
                weight_kg=round(wt, 1) if wt is not None else None,
                rides=rides_n,
                work_kj=round(kj_sum, 0),
                cp_w=cp_w,
                cp_wkg=_wkg(cp_w, wt),
                w_prime_kj=round(cp_fit.w_prime_j / 1000.0, 1) if cp_fit else None,
                p5_w=p5,
                p60_w=p60,
                p300_w=p300,
                p1200_w=p1200,
                p3600_w=p3600,
                p5_wkg=_wkg(p5, wt),
                p60_wkg=_wkg(p60, wt),
                p300_wkg=_wkg(p300, wt),
                p1200_wkg=_wkg(p1200, wt),
                p3600_wkg=_wkg(p3600, wt),
                pred_60s_w=round(cp_fit.predict_power(60), 1) if cp_fit else None,
                pred_300s_w=round(cp_fit.predict_power(300), 1) if cp_fit else None,
                pred_1200s_w=round(cp_fit.predict_power(1200), 1) if cp_fit else None,
                vo2max_power=estimate_cycling_vo2max(best, wt, cp_fit),
            )
        )
    return PowerProgression(
        sport_group=group,
        window_days=window_days,
        step=step,
        latest_weight_kg=round(latest_weight, 1) if latest_weight is not None else None,
        points=points,
    )


def _pct(part: float | None, whole: float | None) -> float | None:
    if part is None or whole is None or whole <= 0:
        return None
    return round((part / whole) * 100.0, 1)


@router.get("/durability", response_model=DurabilityProgression)
def durability_progression(
    session: SessionDep,
    rng: RangeDep,
    window_days: Annotated[int, Query(ge=7, le=365)] = 90,
    step: Annotated[Literal["month", "2weeks"], Query()] = "month",
) -> DurabilityProgression:
    """Rolling fatigue resistance: 5-min and 20-min power fresh vs after 1,500 / 2,000 kJ."""
    lookback = rng.start - timedelta(days=window_days)
    ride_rows = rows(
        session,
        """
        SELECT a.start_time_local::date AS day,
               a.best_300s_after_1500kj_w AS f15_300,
               a.best_1200s_after_1500kj_w AS f15_1200,
               a.best_300s_after_2000kj_w AS f20_300,
               a.best_1200s_after_2000kj_w AS f20_1200,
               MAX(CASE WHEN b.duration_s = 300 THEN b.value END) AS fresh_300,
               MAX(CASE WHEN b.duration_s = 1200 THEN b.value END) AS fresh_1200
        FROM garmin.activity a
        LEFT JOIN garmin.activity_best_effort b
          ON b.activity_id = a.activity_id AND b.metric = 'power' AND b.duration_s IN (300, 1200)
        WHERE a.sport_group = 'ride'
          AND NOT a.exclude_power
          AND a.start_time_local::date BETWEEN :lookback AND :end
        GROUP BY a.activity_id, a.start_time_local::date,
                 a.best_300s_after_1500kj_w, a.best_1200s_after_1500kj_w,
                 a.best_300s_after_2000kj_w, a.best_1200s_after_2000kj_w
        ORDER BY day
        """,
        lookback=lookback,
        end=rng.end,
    )
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for r in ride_rows:
        by_day[r["day"]].append(r)
    days_sorted = sorted(by_day)

    def _max_field(items: list[dict[str, Any]], key: str) -> float | None:
        vals = [float(x[key]) for x in items if x.get(key) is not None]
        return round(max(vals), 1) if vals else None

    points: list[DurabilityPoint] = []
    for step_day in _step_dates(rng.start, rng.end, step):
        win_start = step_day - timedelta(days=window_days - 1)
        lo = bisect_right(days_sorted, win_start - timedelta(days=1))
        hi = bisect_right(days_sorted, step_day)
        items = [r for d in days_sorted[lo:hi] for r in by_day[d]]
        long_rides = sum(1 for r in items if r.get("f15_300") is not None)
        if not items:
            continue
        f300 = _max_field(items, "fresh_300")
        a15_300 = _max_field(items, "f15_300")
        a20_300 = _max_field(items, "f20_300")
        f1200 = _max_field(items, "fresh_1200")
        a15_1200 = _max_field(items, "f15_1200")
        a20_1200 = _max_field(items, "f20_1200")
        if a15_300 is None and a20_300 is None and f300 is None:
            continue
        points.append(
            DurabilityPoint(
                day=step_day,
                long_rides=long_rides,
                fresh_300s_w=f300,
                after_1500kj_300s_w=a15_300,
                after_2000kj_300s_w=a20_300,
                fresh_1200s_w=f1200,
                after_1500kj_1200s_w=a15_1200,
                after_2000kj_1200s_w=a20_1200,
                retention_1500kj_pct=_pct(a15_300, f300),
                retention_2000kj_pct=_pct(a20_300, f300),
            )
        )
    return DurabilityProgression(window_days=window_days, step=step, points=points)
