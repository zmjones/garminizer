"""Power/pace curves: 1 Hz resampling, mean-max values and best efforts over distances."""

from __future__ import annotations

import math
from collections.abc import Iterable

import numpy as np
from numpy.typing import ArrayLike

from garminizer.analytics import FloatArray

STANDARD_DURATIONS_S: tuple[int, ...] = (
    1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 300, 360, 420, 480, 600, 720, 900,
    1200, 1500, 1800, 2400, 2700, 3600, 4500, 5400, 7200, 10800, 14400, 18000,
)  # fmt: skip
STANDARD_DISTANCES_M: tuple[float, ...] = (
    400, 1000, 1609.344, 5000, 10000, 15000, 21097.5, 30000, 42195,
)  # fmt: skip

# Upper physical speed limits (m/s) per sport group for GPS glitch rejection.
SPORT_MAX_SPEED_MPS: dict[str, float] = {
    "ride": 33.5,  # ~120 km/h
    "run": 12.5,  # 45 km/h
    "walk": 6.0,
    "hike": 8.0,
    "swim": 3.5,
    "winter": 40.0,
    "water": 25.0,
}
DEFAULT_MAX_SPEED_MPS = 25.0


def _local_median(values: FloatArray, half_window: int = 5) -> FloatArray:
    """Rolling median over [i - half_window, i + half_window] ignoring NaN."""
    n = values.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    win = 2 * half_window + 1
    padded = np.pad(values, half_window, mode="constant", constant_values=np.nan)
    views = np.lib.stride_tricks.sliding_window_view(padded, win)
    # Suppress warnings on all-NaN windows by falling back to NaN where count == 0.
    valid = np.isfinite(views).any(axis=1)
    out = np.full(n, np.nan, dtype=np.float64)
    if valid.any():
        out[valid] = np.nanmedian(views[valid], axis=1)
    return out


def _neighbor_support(values: FloatArray, threshold: FloatArray, radius: int = 2) -> np.ndarray:
    """Count finite samples in [i - radius, i + radius] >= threshold[i] (including i)."""
    n = values.size
    counts = np.zeros(n, dtype=np.int32)
    for shift in range(-radius, radius + 1):
        if shift == 0:
            shifted = values
        elif shift < 0:
            shifted = np.concatenate((np.full(-shift, np.nan), values[:shift]))
        else:
            shifted = np.concatenate((values[shift:], np.full(shift, np.nan)))
        counts += np.isfinite(shifted) & (shifted >= threshold)
    return counts


# Sustained-power physiological ceilings (window samples at ~1 Hz, max plausible mean watts).
# Generously above world-class road cycling records so legitimate sprints/efforts are untouched,
# while power-meter calibration drift or stuck-oscillating bursts are cleanly rejected.
POWER_DURATION_CEILINGS: tuple[tuple[int, float], ...] = (
    (30, 1100.0),
    (60, 900.0),
    (180, 650.0),
    (300, 580.0),
    (1200, 500.0),
)


def _expand_direction(
    x: FloatArray, mask: np.ndarray, indices: Iterable[int], floor_w: float, bridge: int
) -> None:
    gap = bridge + 1
    for i in indices:
        if mask[i]:
            gap = 0
        elif gap <= bridge:
            v = x[i]
            if not math.isfinite(v):
                gap += 1
            elif v > floor_w:
                mask[i] = True
                gap = 0
            else:
                gap = bridge + 1


def _expand_high_mask(
    x: FloatArray, seed: np.ndarray, *, floor_w: float, bridge: int = 3
) -> np.ndarray:
    """Expand a boolean fault mask outward across contiguous readings above ``floor_w``."""
    mask = seed.copy()
    if not mask.any():
        return mask
    n = x.size
    _expand_direction(x, mask, range(n), floor_w, bridge)
    _expand_direction(x, mask, range(n - 1, -1, -1), floor_w, bridge)
    return mask


def _mask_sustained_power_faults(x: FloatArray) -> None:
    """Mask sustained physiologically impossible bursts in place, shortest window first."""
    n = x.size
    for win, ceiling_w in POWER_DURATION_CEILINGS:
        if n < win:
            continue
        fin = np.isfinite(x)
        csum = np.concatenate(([0.0], np.cumsum(np.where(fin, x, 0.0))))
        ccnt = np.concatenate(([0], np.cumsum(fin.astype(np.int32))))
        cnt = ccnt[win:] - ccnt[:-win]
        means = np.where(cnt >= (win // 2), (csum[win:] - csum[:-win]) / np.maximum(cnt, 1), 0.0)
        hits = np.flatnonzero(means > ceiling_w)
        if hits.size == 0:
            continue
        diff = np.zeros(n + 1, dtype=np.int32)
        diff[hits] += 1
        diff[hits + win] -= 1
        in_hit = np.cumsum(diff[:-1]) > 0
        # Only mask the elevated culprit readings inside flagged windows, then expand their
        # contiguous >500 W edges so surrounding normal riding is preserved.
        culprit = in_hit & np.isfinite(x) & (x > max(500.0, ceiling_w * 0.75))
        if culprit.any():
            x[culprit] = np.nan
            x[_expand_high_mask(x, culprit, floor_w=500.0, bridge=3)] = np.nan


def clean_power(
    values: ArrayLike,
    *,
    max_w: float = 2000.0,
    stuck_min_w: float = 600.0,
    stuck_run: int = 4,
    spike_jump_w: float = 900.0,
) -> FloatArray:
    """Reject power-meter spikes, overload skirts, and sustained drift bursts (set to NaN).

    Removes:
    - negative readings or values above ``max_w`` (plus contiguous > 700 W overload skirts);
    - constant stuck-high runs (spread <= 1 W for >= ``stuck_run`` consecutive samples at
      >= ``stuck_min_w``), typical of ANT+/BLE power meter lock-ups;
    - sustained physiologically impossible windows (calibration/offset drift bursts) and their
      contiguous > 500 W edges;
    - isolated 1-2 sample spikes jumping > ``spike_jump_w`` above local median without
      neighboring support (real sprints ramp across multiple samples).
    """
    x = np.asarray(values, dtype=np.float64).ravel().copy()
    if x.size == 0:
        return x
    overload = np.isfinite(x) & (x > max_w)
    x[~np.isfinite(x) | (x < 0.0) | overload] = np.nan
    if overload.any():
        x[_expand_high_mask(x, overload, floor_w=700.0, bridge=3)] = np.nan

    # Detect frozen/stuck high-power packets (exact or <= 1 W spread for stuck_run+ samples).
    if x.size >= stuck_run:
        i = 0
        n = x.size
        while i < n:
            v = x[i]
            if not math.isfinite(v) or v < stuck_min_w:
                i += 1
                continue
            j = i + 1
            while j < n and math.isfinite(x[j]) and abs(x[j] - v) <= 1.0:
                j += 1
            if j - i >= stuck_run:
                x[i:j] = np.nan
            i = j

    # Reject sustained physiologically impossible bursts (power-meter drift / offset faults).
    _mask_sustained_power_faults(x)

    # Reject unsupported isolated spikes (1-2 samples jumping far above surrounding median).
    if x.size >= 5:
        med = _local_median(x, half_window=5)
        high = np.isfinite(x) & np.isfinite(med) & (x > np.maximum(1100.0, med + spike_jump_w))
        if high.any():
            support = _neighbor_support(x, x * 0.75, radius=2)
            x[high & (support < 3)] = np.nan
    return x


def clean_hr(
    values: ArrayLike,
    *,
    min_bpm: float = 30.0,
    max_bpm: float = 215.0,
    max_spike_bpm: float = 25.0,
) -> FloatArray:
    """Reject physiologically impossible heart-rate readings and isolated strap spikes."""
    x = np.asarray(values, dtype=np.float64).ravel().copy()
    if x.size == 0:
        return x
    bad = ~np.isfinite(x) | (x < min_bpm) | (x > max_bpm)
    x[bad] = np.nan
    if x.size >= 5:
        med = _local_median(x, half_window=5)
        spike = np.isfinite(x) & np.isfinite(med) & (np.abs(x - med) > max_spike_bpm)
        if spike.any():
            # Keep sustained transitions (where >= 3 samples in +/-2 share the new level).
            support = _neighbor_support(x, x - 8.0, radius=2)
            x[spike & (x > med) & (support < 3)] = np.nan
            drop_support = _neighbor_support(-x, -(x + 8.0), radius=2)
            x[spike & (x < med) & (drop_support < 3)] = np.nan
    return x


def clean_speed(
    values: ArrayLike,
    *,
    sport_group: str = "ride",
    max_mps: float | None = None,
    max_spike_mps: float = 10.0,
) -> FloatArray:
    """Reject GPS speed teleports and sport-impossible speeds."""
    x = np.asarray(values, dtype=np.float64).ravel().copy()
    if x.size == 0:
        return x
    cap = (
        max_mps
        if max_mps is not None
        else SPORT_MAX_SPEED_MPS.get(sport_group, DEFAULT_MAX_SPEED_MPS)
    )
    bad = ~np.isfinite(x) | (x < 0.0) | (x > cap)
    x[bad] = np.nan
    if x.size >= 5:
        med = _local_median(x, half_window=5)
        spike = np.isfinite(x) & np.isfinite(med) & ((x - med) > max_spike_mps)
        if spike.any():
            support = _neighbor_support(x, x * 0.85, radius=2)
            x[spike & (support < 3)] = np.nan
    return x


def resample_1hz(t_s: ArrayLike, values: ArrayLike, max_gap_s: float = 10.0) -> FloatArray:
    """Linearly interpolate ``values`` onto a 1 s grid.

    Output index ``i`` corresponds to ``t = t_s[0] + i`` for ``i = 0..floor(t_s[-1] - t_s[0])``
    (``t_s[0]`` = first finite time). ``t_s`` must be ascending; samples with non-finite time
    are dropped, samples with NaN value are skipped (interpolation bridges them). A grid
    second that falls strictly between two valid samples more than ``max_gap_s`` apart is
    NaN; seconds exactly on a valid sample keep its value. Seconds before the first or after
    the last valid sample are NaN. Duplicate timestamps keep the last sample.
    """
    t = np.asarray(t_s, dtype=np.float64).ravel()
    v = np.asarray(values, dtype=np.float64).ravel()
    if t.shape != v.shape:
        raise ValueError(f"t_s and values must be equally long, got {t.size} and {v.size}")
    has_t = np.isfinite(t)
    t, v = t[has_t], v[has_t]
    if t.size == 0:
        return np.empty(0, dtype=np.float64)
    if np.any(np.diff(t) < 0):
        raise ValueError("t_s must be ascending")

    grid = t[0] + np.arange(math.floor(t[-1] - t[0]) + 1, dtype=np.float64)
    out = np.full(grid.size, np.nan)
    has_v = np.isfinite(v)
    tv, vv = t[has_v], v[has_v]
    if tv.size == 0:
        return out
    last_of_run = np.append(np.diff(tv) > 0, True)  # drop duplicate timestamps (keep last)
    tv, vv = tv[last_of_run], vv[last_of_run]

    j = np.searchsorted(tv, grid, side="right") - 1  # last valid sample at or before grid
    inside = (j >= 0) & (grid <= tv[-1])
    jj = np.clip(j, 0, tv.size - 1)
    nxt = np.minimum(jj + 1, tv.size - 1)
    exact = inside & (tv[jj] == grid)
    bridged = inside & (tv[nxt] - tv[jj] <= max_gap_s)
    use = exact | bridged
    out[use] = np.interp(grid[use], tv, vv)
    return out


def mean_max(
    values_1hz: ArrayLike, durations: Iterable[int] = STANDARD_DURATIONS_S
) -> dict[int, float]:
    """Best mean value over every window of each duration (seconds = samples at 1 Hz).

    Uses cumulative sums, O(n) per duration. Windows containing a NaN sample are excluded;
    durations longer than the series or without any NaN-free window are omitted.
    """
    x = np.asarray(values_1hz, dtype=np.float64).ravel()
    n = x.size
    finite = np.isfinite(x)
    csum = np.concatenate(([0.0], np.cumsum(np.where(finite, x, 0.0))))
    cbad = np.concatenate(([0], np.cumsum(~finite)))
    out: dict[int, float] = {}
    for duration in durations:
        d = int(duration)
        if d < 1:
            raise ValueError(f"durations must be >= 1 s, got {duration}")
        if d > n:
            continue
        clean = (cbad[d:] - cbad[:-d]) == 0
        if not clean.any():
            continue
        sums = (csum[d:] - csum[:-d])[clean]
        out[d] = float(np.max(sums)) / d
    return out


def best_distance_times(
    t_s: ArrayLike,
    distance_m: ArrayLike,
    targets_m: Iterable[float] = STANDARD_DISTANCES_M,
) -> dict[float, float]:
    """Fastest elapsed time (s) to cover each target distance.

    For every sample taken as the end point, the start is the point exactly ``target`` metres
    earlier: its time is linearly interpolated between the two samples around that distance
    (when the athlete stood still there, the latest moment at that distance is used). The
    best effort is the minimum over all end samples (vectorised binary search instead of an
    explicit two-pointer loop). Samples with non-finite time or distance are dropped and the
    distance is made non-decreasing (running maximum). Targets longer than the covered
    distance are omitted; keys are the targets as given (as float).
    """
    t = np.asarray(t_s, dtype=np.float64).ravel()
    d = np.asarray(distance_m, dtype=np.float64).ravel()
    if t.shape != d.shape:
        raise ValueError(f"t_s and distance_m must be equally long, got {t.size} and {d.size}")
    ok = np.isfinite(t) & np.isfinite(d)
    t, d = t[ok], d[ok]
    if t.size < 2:
        return {}
    rel = np.maximum.accumulate(d) - d[0]  # covered distance, starts at exactly 0
    total = float(rel[-1])

    out: dict[float, float] = {}
    for target in targets_m:
        goal = float(target)
        if not goal > 0:
            raise ValueError(f"targets must be > 0 m, got {target}")
        if goal > total:
            continue
        start_pos = rel - goal
        ends = np.nonzero(start_pos >= 0)[0]
        s = start_pos[ends]
        i = np.searchsorted(rel, s, side="right") - 1  # last sample at or before the start
        i1 = np.minimum(i + 1, rel.size - 1)
        span = rel[i1] - rel[i]
        frac = np.divide(s - rel[i], span, out=np.zeros_like(span), where=span > 0)
        t_start = t[i] + frac * (t[i1] - t[i])
        out[goal] = float(np.min(t[ends] - t_start))
    return out
