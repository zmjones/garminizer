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
    """Two-parameter Critical Power model: Work(t) = cp_w * t + w_prime_j."""

    cp_w: float
    w_prime_j: float
    r2: float
    durations_used: tuple[int, ...]

    def predict_power(self, duration_s: float) -> float:
        return self.cp_w + self.w_prime_j / max(duration_s, 1.0)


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


def fit_cp_wprime(
    mmp: Mapping[int, float],
    *,
    min_s: int = CP_MIN_DURATION_S,
    max_s: int = CP_MAX_DURATION_S,
) -> CPModel | None:
    """Fit 2-parameter CP and W' from a mean-maximal power map ``{duration_s: watts}``.

    Uses the upper work envelope in ``[min_s, max_s]`` (2-20 min severe domain) so a single
    sub-maximal intermediate duration does not bias the fit downward. Requires at least 3
    valid durations spanning a >= 3x time ratio and positive CP / non-negative W'.
    """
    pts = sorted(
        (int(t), float(p))
        for t, p in mmp.items()
        if min_s <= int(t) <= max_s and math.isfinite(p) and p > 0
    )
    if len(pts) < 3 or pts[-1][0] < pts[0][0] * 3:
        return None

    # Upper work envelope: work W(t) = P(t) * t must be strictly non-decreasing;
    # keep points on the upper convex hull of (t, W(t)) so sub-maximal valleys are excluded.
    work_pts = [(float(t), float(t) * p) for t, p in pts]
    hull: list[tuple[float, float]] = []
    for pt in work_pts:
        while len(hull) >= 2:
            x1, y1 = hull[-2]
            x2, y2 = hull[-1]
            x3, y3 = pt
            # Keep upper hull (including collinear maximal points): drop middle valley if
            # slope (1->2) < slope (2->3).
            if (y2 - y1) * (x3 - x2) < (y3 - y2) * (x2 - x1) - 1e-6:
                hull.pop()
            else:
                break
        hull.append(pt)

    fit_pts = hull if len(hull) >= 3 and hull[-1][0] >= hull[0][0] * 3 else work_pts
    ts = np.array([x for x, _ in fit_pts], dtype=np.float64)
    ws = np.array([y for _, y in fit_pts], dtype=np.float64)
    t_mean = float(np.mean(ts))
    w_mean = float(np.mean(ws))
    denom = float(np.sum((ts - t_mean) ** 2))
    if denom <= 0:
        return None
    cp = float(np.sum((ts - t_mean) * (ws - w_mean)) / denom)
    w_prime = w_mean - cp * t_mean
    if cp <= 30.0 or w_prime < 0.0 or w_prime > 80_000.0:
        return None
    pred = cp * ts + w_prime
    ss_res = float(np.sum((ws - pred) ** 2))
    ss_tot = float(np.sum((ws - w_mean) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 1.0
    return CPModel(
        cp_w=round(cp, 1),
        w_prime_j=round(w_prime, 0),
        r2=round(max(0.0, min(1.0, r2)), 4),
        durations_used=tuple(int(x) for x in ts),
    )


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


def _best_window_index(values_1hz: FloatArray, duration_s: int) -> tuple[int, float] | None:
    """Start index and best mean of a NaN-free window of length ``duration_s``."""
    n = values_1hz.size
    if duration_s < 1 or duration_s > n:
        return None
    finite = np.isfinite(values_1hz)
    csum = np.concatenate(([0.0], np.cumsum(np.where(finite, values_1hz, 0.0))))
    cbad = np.concatenate(([0], np.cumsum(~finite)))
    clean = (cbad[duration_s:] - cbad[:-duration_s]) == 0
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
) -> list[DurabilitySplit]:
    """Best 5-min and 20-min power after burning at least ``after_kj`` kilojoules."""
    p = np.asarray(power_1hz, dtype=np.float64).ravel()
    if p.size < 300:
        return []
    cum_kj = np.cumsum(np.where(np.isfinite(p) & (p > 0), p, 0.0)) / 1000.0
    total_kj = float(cum_kj[-1]) if cum_kj.size else 0.0
    out: list[DurabilitySplit] = []
    for kj in thresholds_kj:
        if kj > 0 and total_kj < kj:
            continue
        start = 0 if kj == 0 else int(np.searchsorted(cum_kj, float(kj), side="left"))
        tail = p[start:]
        if tail.size < 300:
            continue
        h5 = _best_window_index(tail, 300)
        h20 = _best_window_index(tail, 1200)
        b5 = round(h5[1], 1) if h5 is not None and h5[1] > 0 else None
        b20 = round(h20[1], 1) if h20 is not None and h20[1] > 0 else None
        if b5 is not None or b20 is not None:
            out.append(DurabilitySplit(after_kj=int(kj), best_300s_w=b5, best_1200s_w=b20))
    return out
