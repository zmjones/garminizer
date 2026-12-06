"""Tests for cycling physics: CP/W', xPower, W'bal, peak power/VAM windows, durability."""

from __future__ import annotations

import numpy as np
import pytest

from garminizer.analytics.cycling import (
    detect_heats,
    durability_splits,
    estimate_cycling_vo2max,
    fit_cp_wprime,
    ride_power_peaks,
    ride_vam_peaks,
    surge_and_fatigued_sprint_summary,
    torque_cadence_profile,
    w_prime_balance,
    xpower,
)


def test_fit_cp_wprime_recovers_exact_synthetic_model() -> None:
    cp_true, w_true, p_max = 300.0, 20_000.0, 1200.0
    tau = w_true / (p_max - cp_true)
    mmp = {
        t: cp_true + w_true / (t + tau)
        for t in (1, 5, 60, 120, 180, 300, 600, 900, 1200, 1800, 3600)
    }
    model = fit_cp_wprime(mmp)
    assert model is not None
    assert model.cp_w == pytest.approx(cp_true, abs=4.0)
    assert model.w_prime_j == pytest.approx(w_true, abs=800.0)
    assert model.r2 >= 0.99
    assert model.predict_power(60) == pytest.approx(mmp[60], abs=15.0)
    assert model.predict_power(300) == pytest.approx(mmp[300], abs=5.0)
    assert model.predict_power(1200) == pytest.approx(mmp[1200], abs=5.0)


def test_fit_cp_wprime_ignores_submaximal_long_durations() -> None:
    cp_true, w_true, p_max = 280.0, 18_000.0, 1150.0
    tau = w_true / (p_max - cp_true)
    mmp = {
        1: p_max,
        60: cp_true + w_true / (60 + tau),
        180: cp_true + w_true / (180 + tau),
        300: cp_true + w_true / (300 + tau),
        480: cp_true + w_true / (480 + tau),
        600: 250.0,  # sub-maximal valley
        1200: 245.0,  # untested 20-min effort should not collapse CP
    }
    model = fit_cp_wprime(mmp)
    assert model is not None
    assert model.cp_w >= 265.0
    assert model.w_prime_j <= 26_000.0
    assert model.predict_power(60) < 600.0


def test_durability_splits_tolerate_brief_dropouts_and_support_kj_per_kg() -> None:
    # 75 kg rider: 20 kJ/kg = 1500 kJ (7500 s at 200 W), followed by 20 min at 250 W with a
    # 5-second power-meter NaN dropout in the middle (must NOT void the 20-min window).
    p = np.concatenate([np.full(7600, 200.0), np.full(1200, 250.0)])
    p[8000:8005] = np.nan
    splits = durability_splits(p, weight_kg=75.0, thresholds_kj_per_kg=(20,))
    assert len(splits) == 1
    assert splits[0].after_kj == 20
    assert splits[0].best_300s_w == pytest.approx(250.0, abs=0.5)
    assert splits[0].best_1200s_w is not None
    # 5 missing seconds count as 0 W -> 250 * (1195 / 1200) = 248.96 W
    assert splits[0].best_1200s_w == pytest.approx(249.0, abs=0.5)


def test_estimate_cycling_vo2max() -> None:
    mmp = {300: 345.0, 360: 340.0}
    vo2 = estimate_cycling_vo2max(mmp, weight_kg=75.0)
    assert vo2 is not None
    assert vo2 == pytest.approx(10.8 * (340.0 / 75.0) + 7.0, abs=0.2)
    assert estimate_cycling_vo2max(mmp, weight_kg=None) is None


def test_fit_cp_wprime_returns_none_with_insufficient_span() -> None:
    assert fit_cp_wprime({120: 400.0, 180: 360.0}) is None
    assert fit_cp_wprime({180: 360.0, 240: 340.0, 300: 320.0}) is None


def test_xpower_matches_steady_and_penalizes_surges() -> None:
    steady = np.full(600, 250.0)
    xp_steady = xpower(steady)
    assert xp_steady == pytest.approx(250.0, abs=0.5)
    # Alternating 400 W / 100 W (same 250 W mean) yields higher xPower
    surges = np.tile(np.concatenate([np.full(30, 400.0), np.full(30, 100.0)]), 10)
    xp_surges = xpower(surges)
    assert xp_surges is not None and xp_steady is not None and xp_surges > xp_steady + 10.0


def test_w_prime_balance_depletes_and_recovers_and_counts_matches() -> None:
    # CP=300 W, W'=20,000 J. Burn 400 W for 80 s -> -8,000 J (60% remaining = 1 match),
    # then recover at 150 W for 400 s -> recovers above 80%, then burn a second match.
    p = np.concatenate(
        [
            np.full(80, 400.0),
            np.full(400, 150.0),
            np.full(80, 400.0),
            np.full(100, 200.0),
        ]
    )
    bal, min_pct, matches = w_prime_balance(p, cp_w=300.0, w_prime_j=20_000.0)
    assert bal.size == p.size
    assert min_pct < 65.0
    assert matches == 2
    assert bal[79] == pytest.approx(60.0, abs=0.5)
    assert bal[479] > 90.0


def test_ride_power_and_vam_peaks() -> None:
    # 10 min flat at 200 W, then 5 min climb at 350 W gaining 100 m over 1,500 m (6.7%, VAM=1200)
    p = np.concatenate([np.full(600, 200.0), np.full(300, 350.0)])
    hr = np.concatenate([np.full(600, 140.0), np.full(300, 175.0)])
    alt = np.concatenate([np.full(600, 100.0), np.linspace(100.0, 200.0, 300)])
    dist = np.concatenate([np.linspace(0.0, 6000.0, 600), np.linspace(6000.0, 7500.0, 300)])
    peaks = {pk.duration_s: pk for pk in ride_power_peaks(p, hr_1hz=hr, durations=(60, 300))}
    assert peaks[300].value == pytest.approx(350.0)
    assert peaks[300].start_s == 600
    assert peaks[300].avg_hr == pytest.approx(175.0)
    vams = {pk.duration_s: pk for pk in ride_vam_peaks(alt, dist, power_1hz=p, durations=(300,))}
    assert 300 in vams
    assert vams[300].value == pytest.approx(1200.0, abs=15.0)
    assert vams[300].avg_grade_pct == pytest.approx(6.7, abs=0.2)
    assert vams[300].avg_power_w == pytest.approx(350.0, abs=2.0)


def test_durability_splits_tracks_power_after_kj() -> None:
    # 5,000 s at 250 W (1,250 kJ) followed by 600 s at 300 W (180 kJ)
    p = np.concatenate([np.full(5000, 250.0), np.full(600, 300.0)])
    splits = {s.after_kj: s for s in durability_splits(p, thresholds_kj=(0, 1000, 2000))}
    assert 0 in splits and 1000 in splits and 2000 not in splits
    assert splits[0].best_300s_w == pytest.approx(300.0)
    assert splits[1000].best_300s_w == pytest.approx(300.0)
    assert splits[0].best_1200s_w == pytest.approx(275.0, abs=0.5)


def test_detect_heats_splits_multi_race_session() -> None:
    # Warmup (120 s), rest (120 s), Heat 1 (90 s w/ 900 W), rest (180 s), Final (90 s w/ 810 W)
    heat1 = np.concatenate([np.full(75, 280.0), np.full(15, 900.0)])
    final = np.concatenate([np.full(75, 260.0), np.full(15, 810.0)])
    p = np.concatenate([np.full(120, 180.0), np.zeros(120), heat1, np.zeros(180), final])
    cad = np.where(p > 0, 105.0, 0.0)
    spd = np.where(p > 0, 11.0, 0.0)
    heats = detect_heats(p, cadence_1hz=cad, speed_1hz=spd, min_gap_s=60, min_heat_s=45)
    assert len(heats) == 3
    assert heats[1].p15s_w == pytest.approx(900.0)
    assert heats[2].p15s_w == pytest.approx(810.0)
    assert heats[1].max_cadence == pytest.approx(105.0)


def test_torque_cadence_profile_bins_power_and_torque() -> None:
    # 10 samples at 90 rpm / 900 W and 10 samples at 120 rpm / 1200 W (same torque ~95.5 N*m)
    p = np.concatenate([np.full(10, 900.0), np.full(10, 1200.0)])
    c = np.concatenate([np.full(10, 90.0), np.full(10, 120.0)])
    bins = {b.cadence_rpm: b for b in torque_cadence_profile(p, c)}
    assert 90 in bins and 120 in bins
    assert bins[90].peak_power_w == pytest.approx(900.0)
    assert bins[120].peak_power_w == pytest.approx(1200.0)
    assert bins[90].peak_torque_nm == pytest.approx(95.5, abs=0.2)
    assert bins[120].peak_torque_nm == pytest.approx(95.5, abs=0.2)


def test_surge_and_fatigued_sprint_summary() -> None:
    # CP = 300 W (150% = 450 W, 200% = 600 W). Two surges >= 600 W plus one at 500 W.
    p = np.concatenate(
        [
            np.full(30, 250.0),
            np.full(10, 650.0),  # surge >150% and >200%
            np.full(20, 250.0),
            np.full(10, 500.0),  # surge >150% only
            np.full(20, 250.0),
            np.full(15, 720.0),  # surge >150% and >200% while W'bal < 50%
        ]
    )
    wb = np.concatenate([np.full(90, 80.0), np.full(15, 35.0)])
    summary = surge_and_fatigued_sprint_summary(p, wb, cp_w=300.0)
    assert summary.surges_150_cp == 3
    assert summary.surges_200_cp == 2
    assert summary.fatigued_5s_w == pytest.approx(720.0)
    assert summary.fatigued_15s_w == pytest.approx(720.0)
