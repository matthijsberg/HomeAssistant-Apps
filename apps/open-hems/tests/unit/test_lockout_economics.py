"""
Unit Tests for Dynamic Peak Lockout Economics (A/B Cost Comparison & % Threshold)
=================================================================================
Verifies:
  1. Freezing evening with modest price drop + cooling outdoor temp -> do NOT stop (<= 10%).
  2. Cold morning peak with rising outdoor temp + sharp price drop -> STOP (> 10%).
  3. Mild evening sharp peak -> STOP (> 10%); mild modest peak -> do NOT stop (<= 10%).
  4. Configurable percentage variable (`min_saving_pct`) flips decisions cleanly.
  5. In-flight hysteresis prevents chatter right on the threshold boundary.
  6. Idle CV / summer fallback still evaluates pure price spread (> 10% for DHW protection).
  7. Settings API round-trip and validation for `peak_lockout.min_saving_pct`.
"""

import pytest
from api import routes_system
from api.secrets_store import CONFIG_FILE, load_json, save_json
from layer2_calibration.temp_power_model import TempPowerBin, TempPowerModel
from layer3_scheduling.lockout_economics import (
    DEFAULT_MIN_LOCKOUT_SAVING_PCT,
    effective_peak_lockout_settings,
    evaluate_peak_lockout_economics,
    validate_peak_lockout_settings,
)


def _sample_empirical_model() -> TempPowerModel:
    return TempPowerModel(
        bins=[
            TempPowerBin(-3.0, 30, 1800.0, 2600.0, 3500.0, 2650.0, 0.95, 0.24, 8.0),
            TempPowerBin(-1.0, 90, 1740.0, 2420.0, 3620.0, 2500.0, 0.45, 0.16, 20.0),
            TempPowerBin(1.0, 200, 960.0, 1660.0, 2660.0, 1750.0, 0.45, 0.19, 50.0),
            TempPowerBin(3.0, 250, 870.0, 1150.0, 1990.0, 1300.0, 0.10, 0.22, 60.0),
            TempPowerBin(8.0, 500, 720.0, 800.0, 1550.0, 900.0, 0.0, 0.0, 0.0),
        ]
    )


def test_freezing_evening_modest_drop_keeps_running():
    model = _sample_empirical_model()
    n = 40
    prices = [0.475] * 10 + [0.455, 0.445, 0.44, 0.435, 0.425, 0.415, 0.41, 0.405, 0.40, 0.395] + [0.38] * 20
    temps = [2.5 - 0.18 * i for i in range(10)] + [0.5 - 0.12 * i for i in range(10)] + [-0.8] * 20

    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=9,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.5] * n,
        current_room_temp_c=19.8, current_floor_temp_c=23.5, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=DEFAULT_MIN_LOCKOUT_SAVING_PCT,
    )
    assert res.basis == "cv_ab_simulation"
    assert res.saving_pct <= 10.0
    assert res.should_lockout is False
    assert res.startup_penalty_eur > 0.0
    assert res.defrost_kwh_post_incurred > 0.0


def test_cold_morning_peak_rising_temp_triggers_lockout():
    model = _sample_empirical_model()
    n = 40
    prices = [0.50] * 8 + [0.40, 0.38, 0.36, 0.35, 0.34, 0.33, 0.32, 0.31] + [0.30] * 24
    temps = [-2.5 + 0.15 * i for i in range(8)] + [-1.0 + 0.35 * i for i in range(16)] + [4.5] * 16

    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * 8 + [0.5] * 8 + [1.5] * 24, unallocated_kw=[0.5] * n,
        current_room_temp_c=20.0, current_floor_temp_c=24.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    assert res.basis == "cv_ab_simulation"
    assert res.saving_pct > 24.0
    assert res.should_lockout is True
    assert res.defrost_kwh_peak_avoided > res.defrost_kwh_post_incurred


def test_threshold_variable_controls_decision_and_in_flight_hysteresis():
    model = _sample_empirical_model()
    n = 40
    # Mild weather with ~15% raw price drop -> ~9% net saving after COP/startup
    prices = [0.42] * 8 + [0.35] * 32
    temps = [8.0] * 8 + [7.5] * 32

    r_10 = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.5] * n,
        current_room_temp_c=19.8, current_floor_temp_c=22.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    # Lower threshold to 5% -> switches to lockout
    r_5 = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.5] * n,
        current_room_temp_c=19.8, current_floor_temp_c=22.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=5.0,
    )
    # Raise threshold to 25% -> switches to run-through
    r_25 = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.5] * n,
        current_room_temp_c=19.8, current_floor_temp_c=22.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=25.0,
    )
    assert r_5.should_lockout is True
    assert r_25.should_lockout is False
    # Exact same saving_pct regardless of threshold
    assert abs(r_10.saving_pct - r_5.saving_pct) < 1e-6

    # In-flight hysteresis lowers effective threshold by 2%
    r_inflight = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.5] * n,
        current_room_temp_c=19.8, current_floor_temp_c=22.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=r_10.saving_pct + 0.5,
        is_in_flight_continuation=True,
    )
    assert r_inflight.effective_threshold_pct == pytest.approx(r_10.saving_pct + 0.5 - 2.0, abs=0.01)
    assert r_inflight.should_lockout is True


def test_summer_idle_cv_fallback_uses_price_spread():
    n = 32
    prices = [0.40] * 8 + [0.30] * 24  # 25% price drop
    temps = [22.0] * n  # summer -> CV inactive
    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.3] * n,
        min_saving_pct=10.0,
    )
    assert res.basis == "price_spread_idle_cv"
    assert res.saving_pct == pytest.approx(25.0, abs=0.1)
    assert res.should_lockout is True


def test_peak_lockout_settings_validation_and_api_roundtrip(tmp_path, monkeypatch):
    assert effective_peak_lockout_settings({})["min_saving_pct"] == 10.0
    assert validate_peak_lockout_settings({"min_saving_pct": 12.5}) == {"min_saving_pct": 12.5}
    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"min_saving_pct": 80.0})
    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"min_saving_pct": -1.0})
    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"unknown": 5.0})

    cfg_copy = tmp_path / "heatpump_config.json"
    save_json(cfg_copy, load_json(CONFIG_FILE) if CONFIG_FILE.exists() else {})
    monkeypatch.setattr(routes_system, "CONFIG_FILE", cfg_copy)
    monkeypatch.setattr(routes_system, "ensure_active_canonical_plan", lambda *a, **k: None)

    class _H:
        def __init__(self):
            self.sent_json = None
            self.sent_status = 200
        def _send_json(self, data, status=200):
            self.sent_json = data
            self.sent_status = status

    h = _H()
    routes_system.handle_post(h, "/api/settings", {"peak_lockout": {"min_saving_pct": 15.0}})
    assert h.sent_status == 200
    assert h.sent_json is not None
    assert h.sent_json["peak_lockout"]["min_saving_pct"] == 15.0

    h_get = _H()
    routes_system.handle_get(h_get, "/api/settings", {})
    assert h_get.sent_json is not None
    assert h_get.sent_json["peak_lockout"]["min_saving_pct"] == 15.0


def test_rule1_cv_comfort_start_blocks_lockout():
    """Rule 1a: Room already below target - 0.2°C (e.g. 19.5 vs 20.0) blocks forced_off despite huge price drop."""
    model = _sample_empirical_model()
    n = 40
    prices = [0.55] * 8 + [0.25] * 32  # huge 55% price drop
    temps = [7.0] * n
    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.4] * n,
        current_room_temp_c=19.5, current_floor_temp_c=22.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    assert res.should_lockout is False
    assert res.blocked_by == "cv_comfort_start"
    assert res.room_temp_at_start_c == pytest.approx(19.5, abs=0.05)


def test_rule1_cv_comfort_min_blocks_lockout_when_room_drops_below_floor():
    """Rule 1b: Room starts above start gate (19.85°C) but drops below target - 0.5°C during lockout -> blocked."""
    model = _sample_empirical_model()
    n = 40
    prices = [0.55] * 10 + [0.25] * 30
    temps = [-2.0] * 10 + [4.0] * 30
    # Cold floor (19.6°C) means room cools rapidly below 19.5°C during a 2.5h lockout at -2°C
    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=9,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * 10 + [1.5] * 30, unallocated_kw=[0.4] * n,
        current_room_temp_c=19.85, current_floor_temp_c=19.6, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    assert res.should_lockout is False
    assert res.blocked_by == "cv_comfort_min"
    assert res.min_room_temp_lockout_c is not None
    assert res.min_room_temp_lockout_c < 19.5


def test_rule1_in_flight_continuation_ignores_start_margin_but_honors_min_floor():
    """Once already in SG1, slight cooling to 19.7°C is fine as long as min stays >= 19.5°C."""
    model = _sample_empirical_model()
    n = 40
    prices = [0.50] * 4 + [0.30] * 36
    temps = [8.0] * n
    res_ok = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=3,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.4] * n,
        current_room_temp_c=19.7, current_floor_temp_c=22.5, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0, is_in_flight_continuation=True,
    )
    assert res_ok.should_lockout is True
    assert res_ok.blocked_by is None


def test_rule3_insufficient_recovery_headroom_blocks_lockout():
    """Rule 3: Deep frost night where post-peak heat loss >= 85% of net HP capacity -> doordraaien."""
    model = _sample_empirical_model()
    n = 40
    prices = [0.50] * 8 + [0.30] * 32  # 40% price drop, would pass economics alone
    temps = [-2.0] * 8 + [-3.0] * 32   # deep frost, no solar -> heat loss ~8.5 kW vs net cap ~7.3 kW
    act_params = {
        "ua_kw_per_k": 0.40,
        "c_wind_kw_per_k_ms": 0.015,
        "max_heat_kw": 7.0,
        "emitter_kw_per_k": 1.57,
        "thermo_off_cutoff_w": 350.0,
        "thermo_off_room_margin_c": 0.15,
        "surge_decay_slots": 1.5,
    }
    res = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=temps, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.4] * n,
        current_room_temp_c=20.2, current_floor_temp_c=25.0, target_room_temp_c=20.0,
        temp_power_model=model, act_params=act_params, min_saving_pct=10.0,
    )
    assert res.should_lockout is False
    assert res.blocked_by == "insufficient_recovery_headroom"
    assert res.recovery_load_ratio is not None
    assert res.recovery_load_ratio >= 0.85


def test_rule4_cold_start_defrost_penalty_applies_at_or_below_2c():
    """Rule 4: Cold restart at <= 2°C incurs extra defrost penalty; mild weather (> 2°C) incurs 0."""
    model = _sample_empirical_model()
    n = 40
    prices = [0.50] * 8 + [0.30] * 32
    res_cold = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=[1.5] * 8 + [1.0] * 32, prices_eur=prices,
        solar_kw=[0.0] * 8 + [2.0] * 32, unallocated_kw=[0.4] * n,
        current_room_temp_c=20.1, current_floor_temp_c=24.0, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    res_mild = evaluate_peak_lockout_economics(
        hard_start_idx=0, hard_end_idx=7,
        outdoor_temps_c=[8.0] * n, prices_eur=prices,
        solar_kw=[0.0] * n, unallocated_kw=[0.4] * n,
        current_room_temp_c=20.1, current_floor_temp_c=22.5, target_room_temp_c=20.0,
        temp_power_model=model, min_saving_pct=10.0,
    )
    assert res_cold.cold_start_defrost_kwh >= 0.35
    assert res_cold.startup_penalty_eur > res_mild.startup_penalty_eur
    assert res_mild.cold_start_defrost_kwh == 0.0


def test_hp_eco_floor_resolution_and_clamping():
    from layer3_scheduling.lockout_economics import resolve_cv_lockout_floors

    # Normal Daikin Eco preset 19.0°C at 20.5°C setpoint -> min 19.0°C, start 19.3°C
    start_f, min_f, src = resolve_cv_lockout_floors(20.5, eco_room_temp_c=19.0, use_eco_floor=True)
    assert src == "hp_eco_preset"
    assert min_f == 19.0
    assert start_f == 19.3

    # Extreme/misconfigured Eco preset 12.0°C -> safely clamped to target - 2.5°C (18.0°C)
    start_c, min_c, src_c = resolve_cv_lockout_floors(20.5, eco_room_temp_c=12.0, use_eco_floor=True)
    assert src_c == "hp_eco_preset"
    assert min_c == 18.0
    assert start_c == 18.3

    # Disabled use_eco_floor -> falls back to tight setpoint margin (20.3 / 20.0)
    start_d, min_d, src_d = resolve_cv_lockout_floors(20.5, eco_room_temp_c=19.0, use_eco_floor=False)
    assert src_d == "setpoint_margin"
    assert min_d == 20.0
    assert start_d == 20.3


def test_all_day_extreme_plateau_splits_and_optimizes_tail_with_eco_floor():
    """
    Reproduces an extreme all-day high-price day (€0.85-€1.00 from 07:30-19:45, dropping to €0.45 after 20:30):
      1. Macro plateau splits into separate Ochtendspits and Avondspits.
      2. Economic window optimizer aligns evening lockout with the post-peak tariff drop instead of restarting
         mid-peak into €0.90/kWh.
      3. With HP Eco preset (19.0°C), lockout extends dynamically beyond 2.5h up to 5.0h while preserving >= 19.0°C.
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from layer1_data_collection.sanitizer import TelemetrySanitizer
    from layer3_scheduling.central_planner import CentralPlanner
    from layer3_scheduling.plan_store import PlanStore

    ams = ZoneInfo("Europe/Amsterdam")
    now = datetime(2026, 12, 4, 0, 0, tzinfo=ams)
    raw_prices = []
    raw_weather = []
    for i in range(96):
        dt = now + timedelta(minutes=15 * i)
        h = dt.hour + dt.minute / 60.0
        if 7.5 <= h < 11.0:
            p = 0.93
        elif 11.0 <= h < 15.0:
            p = 0.78 if 12.0 <= h < 13.0 else 0.82
        elif 15.0 <= h < 19.75:
            p = 0.96 if 15.5 <= h < 17.5 else 0.90
        elif 19.75 <= h < 20.5:
            p = 0.70
        else:
            p = 0.45
        raw_prices.append({"dt": dt.isoformat(), "price": p})
        raw_weather.append({"dt": dt.isoformat(), "temperature": 6.5 if h < 19.0 else 5.2})

    frame = TelemetrySanitizer.sanitize(
        now=now,
        raw_prices=raw_prices,
        raw_solar=[],
        raw_weather=raw_weather,
        raw_unallocated_matrix=[0.45] * 672,
        current_dhw_temp=49.0,
        current_room_temp=20.5,
        current_floor_temp=22.2,
        target_room_temp=20.5,
        thermostat_setpoint=20.5,
        eco_room_temp=19.0,
        last_hardware_reading_time=now,
        horizon_slots=96,
        step_mins=15,
    )
    plan = CentralPlanner.plan(frame, current_dhw_temp=49.0, store=PlanStore())
    morning = [p for p in plan.dynamic_peaks if p["name"] == "Ochtendspits"]
    evening = [p for p in plan.dynamic_peaks if p["name"] == "Avondspits"]
    assert len(morning) == 1
    assert len(evening) == 1
    assert evening[0]["is_hard_lockout"] is True
    # Dynamically exceeds old 150m cap and aligns end with post-peak drop (20:30)
    assert evening[0]["hard_duration_mins"] >= 240
    assert evening[0]["hard_duration_mins"] <= 300
    assert evening[0]["economics"]["comfort_floor_source"] == "hp_eco_preset"
    assert evening[0]["economics"]["min_comfort_floor_c"] == 19.0
    assert evening[0]["economics"]["saving_pct"] > 20.0


def test_peak_lockout_extended_settings_validation():
    s = effective_peak_lockout_settings({})
    assert s["min_saving_pct"] == 10.0
    assert s["max_lockout_mins"] == 300.0
    assert s["use_hp_eco_floor"] is True

    clean = validate_peak_lockout_settings({
        "min_saving_pct": 8.0,
        "max_lockout_mins": 240,
        "use_hp_eco_floor": False,
    })
    assert clean == {"min_saving_pct": 8.0, "max_lockout_mins": 240.0, "use_hp_eco_floor": False}

    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"max_lockout_mins": 45})
    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"max_lockout_mins": 600})
    with pytest.raises(ValueError):
        validate_peak_lockout_settings({"use_hp_eco_floor": "yes"})
