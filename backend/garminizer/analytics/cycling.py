"""Cycling-specific physiology & physics: CP/W', W'bal, xPower, VAM peaks, durability."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike

from garminizer.analytics import FloatArray

CP_MIN_DURATION_S = 120
CP_MAX_DURATION_S = 1200
PEAK_DURATIONS_S: tuple[int, ...] = (5, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600)
DURABILITY_KJ_THRESHOLDS: tuple[int, ...] = (0, 1000, 2000, 3000)


@dataclass(frozen=True)
class CPModel:
    """Morton 3-parameter Critical Power model: P(t) = cp_w + w_prime_j / (t + tau_s).

    ``tau_s = w_prime_j / (p_max_w - cp_w)`` caps short-duration predictions at neuromuscular
    ``p_max_w`` so 1-min estimates stay physiologically realistic instead of diverging as 1/t.
    """

    cp_w: float
    w_prime_j: float
    r2: float
    durations_used: tuple[int, ...]
    p_max_w: float | None = None
    tau_s: float = 0.0

    def predict_power(self, duration_s: float) -> float:
        return self.cp_w + self.w_prime_j / max(duration_s + self.tau_s, 1.0)


@dataclass(frozen=True)
class RidePeak:
    """Best effort window inside a single ride."""

    duration_s: int
    value: float
    start_s: int
    end_s: int
    avg_power_w: float | None = None
    avg_hr: float | None = None
    avg_grade_pct: float | None = None
    elevation_gain_m: float | None = None


@dataclass(frozen=True)
class DurabilitySplit:
    """Best 5-min and 20-min power after burning at least ``after_kj`` kilojoules."""

    after_kj: int
    best_300s_w: float | None
    best_1200s_w: float | None


@dataclass(frozen=True)
class TrackHeat:
    """One discrete race / heat / warmup block separated by infield rest."""

    index: int
    start_s: int
    end_s: int
    duration_s: int
    avg_power_w: float | None
    np_w: float | None
    p1s_w: float | None
    p5s_w: float | None
    p15s_w: float | None
    p30s_w: float | None
    p60s_w: float | None
    avg_cadence: float | None
    max_cadence: float | None
    min_w_bal_pct: float | None


@dataclass(frozen=True)
class CadenceBin:
    """Peak power and crank torque (N*m) inside a 5-rpm cadence band."""

    cadence_rpm: int
    peak_power_w: float
    p95_power_w: float
    peak_torque_nm: float
    samples: int


@dataclass(frozen=True)
class SurgeSummary:
    """Omnium-style repeated surge counts and fatigued sprint power (at W'bal < 50%)."""

    surges_150_cp: int
    surges_200_cp: int
    fatigued_5s_w: float | None
    fatigued_15s_w: float | None


def _estimate_p_max(mmp: Mapping[int, float]) -> float:
    """Estimate instantaneous neuromuscular ceiling Pmax (W) from short-duration MMP."""
    candidates: list[float] = []
    for dur, mult in ((1, 1.02), (2, 1.04), (3, 1.06), (5, 1.10), (10, 1.18), (15, 1.25)):
        v = mmp.get(dur)
        if v is not None and math.isfinite(v) and v > 0:
            candidates.append(float(v) * mult)
    if candidates:
        return max(600.0, min(2200.0, max(candidates)))
    return 1150.0


def _cp_loss_grid(
    cp_grid: FloatArray,
    w_grid: FloatArray,
    ts: FloatArray,
    ps: FloatArray,
    weights: FloatArray,
    p_max: float,
) -> FloatArray:
    """Asymmetric upper-envelope loss over a (CP, W') grid with a gentle W' prior."""
    cp_3 = cp_grid[:, None, None]
    w_3 = w_grid[None, :, None]
    tau_3 = w_3 / np.maximum(p_max - cp_3, 50.0)
    pred = cp_3 + w_3 / (ts[None, None, :] + tau_3)
    rel = (pred - ps[None, None, :]) / np.maximum(ps[None, None, :], 50.0)
    pen = np.where(rel < 0.0, 40.0 * rel * rel, 0.4 * rel * rel)
    w_prior = 0.04 * ((w_3[:, :, 0] - 18_000.0) / 10_000.0) ** 2
    return np.sum(pen * weights[None, None, :], axis=2) + w_prior


def fit_cp_wprime(
    mmp: Mapping[int, float],
    *,
    min_s: int = CP_MIN_DURATION_S,
    max_s: int = 3600,
) -> CPModel | None:
    """Fit Morton 3-parameter Critical Power ``P(t) = CP + W' / (t + tau)`` on the upper envelope.

    Unlike naive 2-parameter linear regression on [2m, 20m] (which underestimates CP and inflates
    W' whenever 15-20 min has not been tested maximally, and diverges as 1/t at 1 min), this
    solver:
    - anchors ``P_max`` from short sprint efforts (1-15 s) so ``tau = W' / (P_max - CP)`` bends
      the 1-min curve realistically;
    - fits ``(CP, W')`` across ``[60s..3600s]`` with an asymmetric upper-envelope loss (heavily
      penalizing predictions below observed maximal efforts while allowing untested sub-maximal
      durations like an unpaced 20-min ride to sit below the curve);
    - constrains ``W'`` to physiological bounds (6-28 kJ) and ensures ``CP`` is not dragged below
      observed 45-60 min endurance power.
    """
    all_pts = sorted(
        (int(t), float(p))
        for t, p in mmp.items()
        if 60 <= int(t) <= max_s and math.isfinite(p) and p > 0
    )
    core_pts = [(t, p) for t, p in all_pts if min_s <= t <= CP_MAX_DURATION_S]
    if len(core_pts) < 3 or core_pts[-1][0] < core_pts[0][0] * 3:
        return None

    # Enforce monotonic non-increasing observed MMP envelope before fitting.
    mono_p: list[float] = []
    running = 0.0
    for _, p in reversed(all_pts):
        running = max(running, p)
        mono_p.append(running)
    mono_p.reverse()
    ts = np.array([float(t) for t, _ in all_pts], dtype=np.float64)
    ps = np.array(mono_p, dtype=np.float64)

    p_max = max(_estimate_p_max(mmp), float(ps[0]) + 150.0)
    # Aerobic floor: CP should not fall meaningfully below observed 45-60 min power.
    long_p = [p for t, p in zip(ts.tolist(), ps.tolist(), strict=True) if t >= 2700.0]
    cp_floor = max(40.0, (max(long_p) * 0.98) if long_p else float(ps[-1]) * 0.72)
    # Upper bound on CP: cannot exceed the best 3-5 min power.
    mid_p = [p for t, p in zip(ts.tolist(), ps.tolist(), strict=True) if 180.0 <= t <= 480.0]
    cp_ceil = max(cp_floor + 5.0, (max(mid_p) * 0.96) if mid_p else float(ps[0]) * 0.9)

    w_lo, w_hi = 6_000.0, 28_000.0
    # Weight severe/aerobic anchor durations (3-8 min and 15-60 min) slightly higher.
    weights = np.where((ts >= 180.0) & (ts <= 600.0), 1.5, 1.0)
    weights = np.where(ts >= 1200.0, 1.25, weights)

    # Coarse-to-fine 2D grid search (fast, deterministic, zero external deps).
    cp_lo_cur, cp_hi_cur = cp_floor, cp_ceil
    w_lo_cur, w_hi_cur = w_lo, w_hi
    best_cp, best_w = (cp_lo_cur + cp_hi_cur) / 2.0, 18_000.0
    for steps in (45, 31, 25):
        cp_g = np.linspace(cp_lo_cur, cp_hi_cur, steps)
        w_g = np.linspace(w_lo_cur, w_hi_cur, steps)
        idx = int(np.argmin(_cp_loss_grid(cp_g, w_g, ts, ps, weights, p_max)))
        i_cp, i_w = divmod(idx, steps)
        best_cp, best_w = float(cp_g[i_cp]), float(w_g[i_w])
        cp_span = (cp_hi_cur - cp_lo_cur) / max(steps - 1, 1) * 2.5
        w_span = (w_hi_cur - w_lo_cur) / max(steps - 1, 1) * 2.5
        cp_lo_cur, cp_hi_cur = max(cp_floor, best_cp - cp_span), min(cp_ceil, best_cp + cp_span)
        w_lo_cur, w_hi_cur = max(w_lo, best_w - w_span), min(w_hi, best_w + w_span)

    if best_cp <= 30.0 or best_w < 0.0:
        return None
    tau = best_w / max(p_max - best_cp, 50.0)
    pred = best_cp + best_w / (ts + tau)
    ss_res = float(np.sum((ps - pred) ** 2))
    ss_tot = float(np.sum((ps - float(np.mean(ps))) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 1.0
    return CPModel(
        cp_w=round(best_cp, 1),
        w_prime_j=round(best_w, 0),
        r2=round(max(0.0, min(1.0, r2)), 4),
        durations_used=tuple(int(x) for x in ts),
        p_max_w=round(p_max, 0),
        tau_s=round(tau, 2),
    )


def estimate_cycling_vo2max(
    mmp: Mapping[int, float],
    weight_kg: float | None,
    cp_model: CPModel | None = None,
) -> float | None:
    """Power-based cycling VO2max (ml/kg/min) via ACSM / Hawley-Noakes MAP equation.

    Uses ``VO2max = 10.8 * (MAP_w / weight_kg) + 7.0`` where ``MAP_w`` is the 6-minute maximal
    aerobic power (max of observed 360 s MMP and Morton 3P predicted 360 s power, falling back
    to 96% of 5-min MMP). Independent of HR straps and validated for trained cyclists.
    """
    if weight_kg is None or not math.isfinite(weight_kg) or weight_kg <= 25.0:
        return None
    candidates: list[float] = []
    if cp_model is not None:
        candidates.append(cp_model.predict_power(360.0))
    p360 = mmp.get(360)
    if p360 is not None and math.isfinite(p360) and p360 > 0:
        candidates.append(float(p360))
    p300 = mmp.get(300)
    if not candidates and p300 is not None and math.isfinite(p300) and p300 > 0:
        candidates.append(float(p300) * 0.96)
    if not candidates:
        return None
    map_w = max(candidates)
    vo2 = 10.8 * (map_w / weight_kg) + 7.0
    if not math.isfinite(vo2) or vo2 < 20.0 or vo2 > 95.0:
        return None
    return round(vo2, 1)


def xpower(power_1hz: ArrayLike, tau_s: float = 25.0) -> float | None:
    """Skiba xPower: 25 s exponentially-weighted average raised to the 4th power, then 4th root."""
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    if p.size < 25 or np.count_nonzero(np.isfinite(p)) < 25:
        return None
    alpha = 1.0 - math.exp(-1.0 / tau_s)
    ewma: float | None = None
    acc = 0.0
    count = 0
    for val in p.tolist():
        if not math.isfinite(val):
            continue
        ewma = val if ewma is None else ewma + (val - ewma) * alpha
        count += 1
        if count >= 25:
            acc += ewma**4
    n_used = count - 24
    if n_used <= 0:
        return None
    return float((acc / n_used) ** 0.25)


def w_prime_balance(
    power_1hz: ArrayLike, cp_w: float, w_prime_j: float
) -> tuple[FloatArray, float, int]:
    """Froncioni-Clarke differential W'bal at 1 Hz.

    Returns ``(w_bal_pct_array, min_w_bal_pct, matches_burned)`` where a match is counted
    each time W'bal drops below 70% and recovers above 80% (or ends below 70%).
    """
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    if p.size == 0 or cp_w <= 0 or w_prime_j <= 0:
        return np.empty(0, dtype=np.float64), 100.0, 0
    w_bal = float(w_prime_j)
    out = np.empty(p.size, dtype=np.float64)
    min_bal = w_bal
    in_match = False
    matches = 0
    low_thresh = 0.70 * w_prime_j
    high_thresh = 0.80 * w_prime_j
    for i, raw in enumerate(p.tolist()):
        pwr = raw if math.isfinite(raw) else 0.0
        if pwr > cp_w:
            w_bal -= pwr - cp_w
        else:
            w_bal += (w_prime_j - w_bal) * (cp_w - pwr) / w_prime_j
        w_bal = min(w_bal, w_prime_j)
        min_bal = min(min_bal, w_bal)
        if not in_match and w_bal < low_thresh:
            in_match = True
            matches += 1
        elif in_match and w_bal >= high_thresh:
            in_match = False
        out[i] = (w_bal / w_prime_j) * 100.0
    min_pct = max(-50.0, (min_bal / w_prime_j) * 100.0)
    return out, round(min_pct, 1), matches


def _best_window_index(
    values_1hz: FloatArray, duration_s: int, *, max_missing_frac: float = 0.05
) -> tuple[int, float] | None:
    """Start index and best mean over ``duration_s`` seconds (missing <= ``max_missing_frac``).

    Missing/dropout samples within the allowed tolerance count as 0 W in the numerator while
    dividing by the full ``duration_s`` (standard cycling MMP convention), so a brief dropout
    never inflates power and a 1-second blip never voids a 20-minute climb.
    """
    n = values_1hz.size
    if duration_s < 1 or duration_s > n:
        return None
    finite = np.isfinite(values_1hz)
    csum = np.concatenate(([0.0], np.cumsum(np.where(finite, values_1hz, 0.0))))
    cbad = np.concatenate(([0], np.cumsum(~finite)))
    max_bad = int(duration_s * max_missing_frac) if duration_s >= 30 else 0
    clean = (cbad[duration_s:] - cbad[:-duration_s]) <= max_bad
    if not clean.any():
        return None
    means = np.where(clean, (csum[duration_s:] - csum[:-duration_s]) / duration_s, -np.inf)
    idx = int(np.argmax(means))
    val = float(means[idx])
    return (idx, val) if math.isfinite(val) else None


def ride_power_peaks(
    power_1hz: ArrayLike,
    *,
    hr_1hz: ArrayLike | None = None,
    t0_s: int = 0,
    durations: Iterable[int] = PEAK_DURATIONS_S,
) -> list[RidePeak]:
    """Best power windows in a single ride with start/end timestamps and concurrent HR."""
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    hr = np.asarray(hr_1hz, dtype=np.float64).ravel() if hr_1hz is not None else None
    out: list[RidePeak] = []
    for d in durations:
        hit = _best_window_index(p, int(d))
        if hit is None:
            continue
        idx, val = hit
        if val <= 0:
            continue
        avg_hr: float | None = None
        if hr is not None and hr.size == p.size:
            seg = hr[idx : idx + int(d)]
            fin = seg[np.isfinite(seg)]
            if fin.size >= max(1, int(d) // 2):
                avg_hr = round(float(np.mean(fin)), 1)
        out.append(
            RidePeak(
                duration_s=int(d),
                value=round(val, 1),
                start_s=t0_s + idx,
                end_s=t0_s + idx + int(d),
                avg_power_w=round(val, 1),
                avg_hr=avg_hr,
            )
        )
    return out


def ride_vam_peaks(
    altitude_1hz: ArrayLike,
    distance_1hz: ArrayLike,
    *,
    power_1hz: ArrayLike | None = None,
    hr_1hz: ArrayLike | None = None,
    t0_s: int = 0,
    durations: Iterable[int] = (60, 120, 300, 600, 1200, 1800, 3600),
    min_gain_m: float = 15.0,
    min_grade_pct: float = 2.0,
) -> list[RidePeak]:
    """Best VAM (vertical ascent m/h) climbing windows with grade, power, and HR."""
    alt = np.asarray(altitude_1hz, dtype=np.float64).ravel()
    dist = np.asarray(distance_1hz, dtype=np.float64).ravel()
    n = alt.size
    if n < 60 or dist.size != n:
        return []
    pwr = np.asarray(power_1hz, dtype=np.float64).ravel() if power_1hz is not None else None
    hr = np.asarray(hr_1hz, dtype=np.float64).ravel() if hr_1hz is not None else None
    ok = np.isfinite(alt) & np.isfinite(dist)
    out: list[RidePeak] = []
    for dur in durations:
        d = int(dur)
        if d >= n:
            continue
        gain = alt[d:] - alt[:-d]
        ddist = dist[d:] - dist[:-d]
        valid = ok[d:] & ok[:-d] & (gain >= min_gain_m) & (ddist > 10.0)
        grade = np.where(valid, (gain / np.where(ddist > 0, ddist, 1.0)) * 100.0, -np.inf)
        valid &= grade >= min_grade_pct
        if not valid.any():
            continue
        vam = np.where(valid, gain * (3600.0 / d), -np.inf)
        idx = int(np.argmax(vam))
        best_vam = float(vam[idx])
        if not math.isfinite(best_vam) or best_vam <= 0 or best_vam > 3000.0:
            continue
        avg_p: float | None = None
        if pwr is not None and pwr.size == n:
            seg = pwr[idx : idx + d]
            fin = seg[np.isfinite(seg)]
            if fin.size >= d // 2:
                avg_p = round(float(np.mean(fin)), 1)
        avg_hr: float | None = None
        if hr is not None and hr.size == n:
            seg = hr[idx : idx + d]
            fin = seg[np.isfinite(seg)]
            if fin.size >= d // 2:
                avg_hr = round(float(np.mean(fin)), 1)
        out.append(
            RidePeak(
                duration_s=d,
                value=round(best_vam, 0),
                start_s=t0_s + idx,
                end_s=t0_s + idx + d,
                avg_power_w=avg_p,
                avg_hr=avg_hr,
                avg_grade_pct=round(float(grade[idx]), 1),
                elevation_gain_m=round(float(gain[idx]), 1),
            )
        )
    return out


def durability_splits(
    power_1hz: ArrayLike,
    thresholds_kj: Iterable[int] = DURABILITY_KJ_THRESHOLDS,
    *,
    weight_kg: float | None = None,
    thresholds_kj_per_kg: Iterable[int] | None = None,
) -> list[DurabilitySplit]:
    """Best 5-min and 20-min power after burning prior work (in kJ or kJ/kg).

    When ``thresholds_kj_per_kg`` and a valid ``weight_kg`` are given, each threshold is
    evaluated at ``kj_per_kg * weight_kg`` kilojoules and ``DurabilitySplit.after_kj`` stores
    the kJ/kg bucket (or absolute kJ when ``thresholds_kj_per_kg`` is not used).
    """
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    if p.size < 300:
        return []
    cum_kj = np.cumsum(np.where(np.isfinite(p) & (p > 0), p, 0.0)) / 1000.0
    total_kj = float(cum_kj[-1]) if cum_kj.size else 0.0
    use_rel = thresholds_kj_per_kg is not None and weight_kg is not None and weight_kg > 25.0
    pairs: list[tuple[int, float]] = (
        [(int(k), float(k) * float(weight_kg)) for k in thresholds_kj_per_kg]  # type: ignore[arg-type, union-attr]
        if use_rel
        else [(int(k), float(k)) for k in thresholds_kj]
    )
    out: list[DurabilitySplit] = []
    for label_val, target_kj in pairs:
        if target_kj > 0 and total_kj < target_kj:
            continue
        start = 0 if target_kj <= 0 else int(np.searchsorted(cum_kj, target_kj, side="left"))
        tail = p[start:]
        if tail.size < 300:
            continue
        h5 = _best_window_index(tail, 300)
        h20 = _best_window_index(tail, 1200)
        b5 = round(h5[1], 1) if h5 is not None and h5[1] > 0 else None
        b20 = round(h20[1], 1) if h20 is not None and h20[1] > 0 else None
        if b5 is not None or b20 is not None:
            out.append(DurabilitySplit(after_kj=label_val, best_300s_w=b5, best_1200s_w=b20))
    return out


def _heat_peak(seg: FloatArray, dur: int) -> float | None:
    hit = _best_window_index(seg, dur)
    return round(hit[1], 1) if hit is not None and hit[1] > 0 else None


def _bridge_short_gaps(active: list[bool], min_gap_s: int) -> list[bool]:
    out = list(active)
    n = len(out)
    i = 0
    while i < n:
        if out[i]:
            i += 1
            continue
        j = i
        while j < n and not out[j]:
            j += 1
        if i > 0 and j < n and (j - i) < min_gap_s:
            for k in range(i, j):
                out[k] = True
        i = j
    return out


def _build_heat(
    index: int,
    start: int,
    end: int,
    p: FloatArray,
    *,
    cad: FloatArray | None,
    wb: FloatArray | None,
    t0_s: int,
) -> TrackHeat | None:
    seg_p = p[start:end]
    fin_p = seg_p[np.isfinite(seg_p) & (seg_p >= 0)]
    avg_p = round(float(np.mean(fin_p)), 1) if fin_p.size >= 10 else None
    p1 = _heat_peak(seg_p, 1)
    if not ((avg_p is not None and avg_p >= 35.0) or (p1 is not None and p1 >= 200.0)):
        return None
    xp = xpower(seg_p)
    avg_c: float | None = None
    max_c: float | None = None
    if cad is not None and cad.size == p.size:
        sc = cad[start:end]
        fc = sc[np.isfinite(sc) & (sc > 0)]
        if fc.size >= 5:
            avg_c = round(float(np.mean(fc)), 0)
            max_c = round(float(np.max(fc)), 0)
    min_wb: float | None = None
    if wb is not None and wb.size == p.size:
        sw = wb[start:end]
        fw = sw[np.isfinite(sw)]
        if fw.size > 0:
            min_wb = round(float(np.min(fw)), 1)
    return TrackHeat(
        index=index,
        start_s=t0_s + start,
        end_s=t0_s + end,
        duration_s=end - start,
        avg_power_w=avg_p,
        np_w=round(xp, 1) if xp is not None else None,
        p1s_w=p1,
        p5s_w=_heat_peak(seg_p, 5),
        p15s_w=_heat_peak(seg_p, 15),
        p30s_w=_heat_peak(seg_p, 30),
        p60s_w=_heat_peak(seg_p, 60),
        avg_cadence=avg_c,
        max_cadence=max_c,
        min_w_bal_pct=min_wb,
    )


def detect_heats(
    power_1hz: ArrayLike,
    *,
    cadence_1hz: ArrayLike | None = None,
    speed_1hz: ArrayLike | None = None,
    w_bal_pct: ArrayLike | None = None,
    t0_s: int = 0,
    min_gap_s: int = 60,
    min_heat_s: int = 45,
) -> list[TrackHeat]:
    """Segment a multi-race session (e.g. TNR Omnium / Keirin night) into discrete heats.

    A heat break occurs whenever active riding stops (speed < 1.5 m/s, or power < 15 W and
    cadence < 20 rpm when speed is absent) for at least ``min_gap_s`` continuous seconds.
    """
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    n = p.size
    if n < min_heat_s:
        return []
    cad = np.asarray(cadence_1hz, dtype=np.float64).ravel() if cadence_1hz is not None else None
    spd = np.asarray(speed_1hz, dtype=np.float64).ravel() if speed_1hz is not None else None
    wb = np.asarray(w_bal_pct, dtype=np.float64).ravel() if w_bal_pct is not None else None

    p_active = np.isfinite(p) & (p >= 15.0)
    c_active = (cad is not None and cad.size == n) and (np.isfinite(cad) & (cad >= 20.0))
    if spd is not None and spd.size == n and np.isfinite(spd).sum() >= min_heat_s:
        active = (np.isfinite(spd) & (spd >= 1.5)) | p_active
    else:
        active = p_active | (c_active if isinstance(c_active, np.ndarray) else False)

    active_list = _bridge_short_gaps(active.tolist(), min_gap_s)
    heats: list[TrackHeat] = []
    i = 0
    while i < n:
        if not active_list[i]:
            i += 1
            continue
        j = i
        while j < n and active_list[j]:
            j += 1
        if (j - i) >= min_heat_s:
            heat = _build_heat(len(heats) + 1, i, j, p, cad=cad, wb=wb, t0_s=t0_s)
            if heat is not None:
                heats.append(heat)
        i = j
    return heats


def torque_cadence_profile(
    power_w: ArrayLike,
    cadence_rpm: ArrayLike,
    *,
    bin_width: int = 5,
    min_cad: int = 55,
    max_cad: int = 145,
) -> list[CadenceBin]:
    """Force-velocity profile: peak power (W) and crank torque (N*m) per cadence band."""
    p = np.asarray(power_w, dtype=np.float64).ravel()
    c = np.asarray(cadence_rpm, dtype=np.float64).ravel()
    if p.size == 0 or c.size != p.size:
        return []
    valid = (
        np.isfinite(p) & np.isfinite(c) & (p > 0.0) & (c >= min_cad) & (c <= max_cad + bin_width)
    )
    if not valid.any():
        return []
    pv = p[valid]
    cv = c[valid]
    omega = 2.0 * math.pi * cv / 60.0
    torque = pv / omega
    # Reject physically impossible crank torque (> 260 N*m) artifacts.
    ok = torque <= 260.0
    pv, cv, torque = pv[ok], cv[ok], torque[ok]
    if pv.size == 0:
        return []
    bins = (np.floor(cv / bin_width) * bin_width).astype(np.int32)
    out: list[CadenceBin] = []
    for b in range(min_cad, max_cad + 1, bin_width):
        m_bin = bins == b
        cnt = int(m_bin.sum())
        if cnt < 3:
            continue
        pb = pv[m_bin]
        tb = torque[m_bin]
        out.append(
            CadenceBin(
                cadence_rpm=b,
                peak_power_w=round(float(np.max(pb)), 0),
                p95_power_w=round(float(np.percentile(pb, 95)), 0),
                peak_torque_nm=round(float(np.max(tb)), 1),
                samples=cnt,
            )
        )
    return out


def _count_surges(p: FloatArray, threshold_w: float, min_dur_s: int = 3, gap_s: int = 10) -> int:
    above = (np.isfinite(p) & (p >= threshold_w)).tolist()
    n = len(above)
    count = 0
    i = 0
    last_end = -gap_s - 1
    while i < n:
        if not above[i]:
            i += 1
            continue
        j = i
        while j < n and above[j]:
            j += 1
        if (j - i) >= min_dur_s and (i - last_end) >= gap_s:
            count += 1
            last_end = j
        i = j
    return count


def surge_and_fatigued_sprint_summary(
    power_1hz: ArrayLike,
    w_bal_pct: ArrayLike | None,
    cp_w: float | None,
) -> SurgeSummary:
    """Count Omnium-style surges (>150% / >200% CP) and best sprint power when W'bal < 50%."""
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    if p.size == 0:
        return SurgeSummary(0, 0, None, None)
    t150 = (cp_w * 1.5) if cp_w and cp_w > 50 else 450.0
    t200 = (cp_w * 2.0) if cp_w and cp_w > 50 else 650.0
    s150 = _count_surges(p, t150)
    s200 = _count_surges(p, t200)
    f5: float | None = None
    f15: float | None = None
    if w_bal_pct is not None:
        wb = np.asarray(w_bal_pct, dtype=np.float64).ravel()
        if wb.size == p.size:
            fatigued = np.where(np.isfinite(wb) & (wb < 50.0), p, np.nan)
            f5 = _heat_peak(fatigued, 5)
            f15 = _heat_peak(fatigued, 15)
    return SurgeSummary(
        surges_150_cp=s150,
        surges_200_cp=s200,
        fatigued_5s_w=f5,
        fatigued_15s_w=f15,
    )
