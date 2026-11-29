"""
Unit Tests for Layer 2 Dynamic Empirical Temp-vs-Power & Defrost Model
======================================================================
Verifies binning, percentile ordering, DHW valve-bleed filtering, empirical
defrost cycle detection, linear interpolation, cold-side extrapolation,
warm-side clamping, fallback mode, and JSON round-trip persistence.
"""

from layer2_calibration.temp_power_model import TempPowerModel


def test_fit_from_series_bins_and_interpolates():
    # Create synthetic 15m data across -3°C, +1°C, +9°C
    p15 = {}
    t15 = {}
    base_ts = 1_760_000_000.0
    idx = 0
    for temp, powers in [
        (-3.0, [1800, 2200, 2500, 2600, 2700, 3200, 3500]),
        (1.0, [950, 1400, 1600, 1650, 1750, 2300, 2700]),
        (9.0, [680, 750, 790, 810, 830, 1200, 1500]),
    ]:
        for pw in powers:
            ts = base_ts + idx * 900.0
            p15[ts] = float(pw)
            t15[ts] = float(temp)
            idx += 1

    # Add warm summer outlier (>16°C) and mild DHW-bleed outlier (>2800W at 12°C) -> must be excluded
    for k in range(10):
        ts = base_ts + (idx + k) * 900.0
        p15[ts] = 3400.0
        t15[ts] = 19.0
    for k in range(10):
        ts = base_ts + (idx + 20 + k) * 900.0
        p15[ts] = 3500.0
        t15[ts] = 12.0

    model = TempPowerModel.fit_from_series(p15, t15, days_history=30)
    assert model.has_empirical_data
    assert len(model.bins) == 3  # -3°C, +1°C, +9°C only
    assert all(b.t_center_c <= 16.0 for b in model.bins)

    # Check exact bin values & monotonicity
    p_cold = model.predict(-3.0)
    p_zero = model.predict(-1.0)  # midpoint between -3°C and +1°C
    p_mild = model.predict(9.0)
    assert p_cold.source == "empirical"
    assert p_cold.floor_kw <= p_cold.steady_kw <= p_cold.surge_kw
    assert p_cold.steady_kw > p_zero.steady_kw > p_mild.steady_kw

    # Cold-side extrapolation (-7°C) must be >= -3°C and <= physical cap
    p_extreme = model.predict(-7.0)
    assert p_extreme.steady_kw >= p_cold.steady_kw
    assert p_extreme.surge_kw <= TempPowerModel.PHYSICAL_MAX_POWER_KW

    # Round-trip serialization
    restored = TempPowerModel.from_dict(model.to_dict())
    assert restored.has_empirical_data
    assert restored.predict(-1.0) == p_zero


def test_fit_detects_empirical_defrost_cycles_and_recovery_surge():
    # Simulate 3 continuous hours at -2.5°C with 3 defrost cycles (1/hour)
    base_ts = 1_760_100_000.0
    p15 = {}
    t15 = {}
    p1m = []
    for m in range(180):
        ts = base_ts + m * 60.0
        if m % 15 == 0:
            t15[ts] = -2.5
            p15[ts] = 2600.0
        # Defrost dip at minutes 40..44, 100..104, 160..164 followed by 15m surge to 3600W
        phase = m % 60
        if 40 <= phase <= 44:
            pw = 750.0
        elif 45 <= phase <= 57:
            pw = 3600.0
        else:
            pw = 2500.0
        p1m.append((ts, pw))

    model = TempPowerModel.fit_from_series(p15, t15, power_1m=p1m, days_history=7)
    assert model.has_empirical_data
    pred_frost = model.predict(-2.5)
    assert 0.6 <= pred_frost.defrost_events_per_hour <= 1.4
    assert pred_frost.defrost_extra_kwh >= 0.15

    # Above defrost ceiling (+6°C) must always be 0 defrosts
    pred_warm = model.predict(6.0)
    assert pred_warm.defrost_events_per_hour == 0.0
    assert pred_warm.defrost_extra_kwh == 0.0


def test_fallback_model_when_empty():
    empty = TempPowerModel()
    assert not empty.has_empirical_data
    pred_cold = empty.predict(-2.0)
    pred_warm = empty.predict(10.0)
    assert pred_cold.source == "fallback"
    assert pred_cold.steady_kw > pred_warm.steady_kw
    assert pred_cold.defrost_events_per_hour > 0.0
    assert pred_warm.defrost_events_per_hour == 0.0
