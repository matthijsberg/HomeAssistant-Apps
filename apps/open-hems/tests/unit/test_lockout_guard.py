"""
Unit & Integration Tests for Peak Lockout Comfort & DHW-Completion Guards (Rules 1 & 2)
=======================================================================================
Verifies:
  1. Layer 4 live guard finishes active DHW runs (autonomous or in-flight SG4) before SG1.
  2. Layer 4 live guard defers SG1 when boiler is below 42°C comfort floor.
  3. After DHW finishes, live guard checks CV comfort (>= setpoint - 0.2°C):
     - If comfortable -> engages forced_off for remainder of peak.
     - If below comfort -> stays normal/SG2 and triggers replan.
  4. Mid-lockout CV comfort breach (< setpoint - 0.5°C) releases SG1; minor cooling
     (e.g. 19.7°C while in SG1) does not chatter.
  5. Layer 3 CentralPlanner trims hard lockout start to let DHW finish, then checks
     post-DHW CV comfort before scheduling forced_off for the remainder of the peak.
"""

from datetime import datetime, timedelta, timezone

from layer1_data_collection.sanitizer import CleanTelemetryFrame, TelemetrySlot
from layer3_scheduling.central_planner import CentralPlanner
from layer3_scheduling.plan_store import PlanStore
from layer4_control.lockout_guard import evaluate_live_lockout_guard
from models.canonical import Quality


def test_live_guard_finishes_autonomous_dhw_run_before_forced_off():
    res = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=True,
        in_flight_dhw_run=None,
        tank_temp_c=41.4,
        dhw_setpoint_c=48.0,
        room_temp_c=20.0,
        room_setpoint_c=20.0,
        currently_in_sg1=False,
    )
    assert res.deferred is True
    assert res.guard_type == "dhw_finish_first"
    assert res.effective_requested_mode == "normal"


def test_live_guard_finishes_in_flight_sg4_run_before_forced_off():
    res = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=True,
        in_flight_dhw_run={"mode": "forced_on", "target_temp_c": 50.0},
        tank_temp_c=46.0,
        dhw_setpoint_c=48.0,
        room_temp_c=20.2,
        room_setpoint_c=20.0,
        currently_in_sg1=False,
    )
    assert res.deferred is True
    assert res.guard_type == "dhw_finish_first"
    assert res.effective_requested_mode == "forced_on"


def test_live_guard_blocks_lockout_when_boiler_below_comfort_floor():
    res = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        in_flight_dhw_run=None,
        tank_temp_c=41.2,
        dhw_setpoint_c=48.0,
        room_temp_c=20.2,
        room_setpoint_c=20.0,
        currently_in_sg1=False,
    )
    assert res.deferred is True
    assert res.guard_type == "dhw_comfort_floor"
    assert res.effective_requested_mode == "normal"


def test_live_guard_after_dhw_completes_engages_forced_off_if_cv_ok():
    res = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        in_flight_dhw_run=None,
        tank_temp_c=48.0,
        dhw_setpoint_c=48.0,
        room_temp_c=19.9,
        room_setpoint_c=20.0,
        currently_in_sg1=False,
        prev_dhw_heating_observed=True,
    )
    assert res.deferred is False
    assert res.effective_requested_mode == "forced_off"
    assert res.trigger_replan is True


def test_live_guard_uses_hp_eco_floor_for_start_and_min():
    # Room at 20.0°C vs setpoint 20.5°C: without Eco floor (start 20.3°C), blocked;
    # WITH Daikin Eco floor 19.0°C (start 19.3°C, min 19.0°C), allowed cleanly.
    res_eco_ok = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        tank_temp_c=49.0,
        room_temp_c=20.0,
        room_setpoint_c=20.5,
        eco_room_temp_c=19.0,
        use_eco_floor=True,
        currently_in_sg1=False,
    )
    assert res_eco_ok.deferred is False
    assert res_eco_ok.effective_requested_mode == "forced_off"

    # Drops below Eco floor (18.9°C < 19.0°C) -> releases SG1 immediately
    res_eco_release = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        tank_temp_c=49.0,
        room_temp_c=18.9,
        room_setpoint_c=20.5,
        eco_room_temp_c=19.0,
        use_eco_floor=True,
        currently_in_sg1=True,
    )
    assert res_eco_release.deferred is True
    assert res_eco_release.guard_type == "cv_comfort_min"
    assert res_eco_release.effective_requested_mode == "normal"


def test_live_guard_after_dhw_completes_blocks_forced_off_if_cv_too_cold():
    res = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        in_flight_dhw_run=None,
        tank_temp_c=48.0,
        dhw_setpoint_c=48.0,
        room_temp_c=19.5,
        room_setpoint_c=20.0,
        currently_in_sg1=False,
        prev_dhw_heating_observed=True,
    )
    assert res.deferred is True
    assert res.guard_type == "cv_comfort_start"
    assert res.effective_requested_mode == "normal"
    assert res.trigger_replan is True


def test_live_guard_mid_lockout_hysteresis_and_min_floor():
    # Already in SG1 at 19.7°C (between 19.5 and 19.8) -> stay in SG1
    res_hold = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        tank_temp_c=49.0,
        room_temp_c=19.7,
        room_setpoint_c=20.0,
        currently_in_sg1=True,
    )
    assert res_hold.deferred is False
    assert res_hold.effective_requested_mode == "forced_off"

    # Drops below 19.5°C -> release SG1 immediately
    res_release = evaluate_live_lockout_guard(
        "forced_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        tank_temp_c=49.0,
        room_temp_c=19.4,
        room_setpoint_c=20.0,
        currently_in_sg1=True,
    )
    assert res_release.deferred is True
    assert res_release.guard_type == "cv_comfort_min"
    assert res_release.effective_requested_mode == "normal"
    assert res_release.trigger_replan is True


def test_live_guard_dhw_finish_during_advised_off_triggers_replan():
    res = evaluate_live_lockout_guard(
        "advised_off",
        is_dhw_enabled=True,
        dhw_heating_observed=False,
        tank_temp_c=48.5,
        room_temp_c=20.0,
        room_setpoint_c=20.0,
        prev_dhw_heating_observed=True,
    )
    assert res.deferred is False
    assert res.effective_requested_mode == "advised_off"
    assert res.trigger_replan is True


def _build_peak_frame(room_temp_c: float, floor_temp_c: float) -> CleanTelemetryFrame:
    t0 = datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc)
    slots = []
    for i in range(96):
        dt = t0 + timedelta(minutes=15 * i)
        # Sharp 2.5h evening peak starting right now (slots 0..9 at €0.55 vs €0.24 rest of day)
        price = 0.55 if i < 10 else 0.24
        slots.append(
            TelemetrySlot(
                slot_idx=i,
                dt=dt,
                label=dt.strftime("%H:%M"),
                price_all_in=price,
                price_quality=Quality.GOOD,
                outdoor_temp_c=8.0,
                solar_kw=0.0,
                solar_rad_w_m2=0.0,
                wind_speed_ms=2.0,
                unallocated_kw=0.4,
                dhw_temp_c=44.0,
                room_temp_c=room_temp_c,
                floor_temp_c=floor_temp_c,
            )
        )
    return CleanTelemetryFrame(
        timestamp=t0,
        is_fresh=True,
        freshness_age_seconds=0.0,
        resolution_minutes=15,
        slots=slots,
        is_dhw_enabled=True,
        is_space_heating_enabled=True,
        metadata={
            "current_room_temp_c": room_temp_c,
            "current_floor_temp_c": floor_temp_c,
            "target_room_temp_c": 20.0,
            "baseline_comfort_temp_c": 20.0,
            "thermostat_setpoint_c": 20.0,
        },
    )


def test_central_planner_rule2_finishes_dhw_then_locks_out_if_cv_comfortable():
    frame = _build_peak_frame(room_temp_c=20.3, floor_temp_c=22.5)
    store = PlanStore(persistence_path=None)
    plan = CentralPlanner.plan(
        frame=frame,
        current_dhw_temp=44.0,
        dhw_compressor_running=True,
        store=store,
        dhw_engine="daikin_first",
        min_lockout_saving_pct=10.0,
    )
    modes = [getattr(s.mode_code, "value", str(s.mode_code)) for s in plan.slots[:10]]
    # First slots let DHW finish (not forced_off), then remaining peak slots engage forced_off
    assert modes[0] != "forced_off"
    assert any(m == "forced_off" for m in modes[2:10])


def test_central_planner_rule2_finishes_dhw_and_skips_lockout_if_cv_too_cold():
    frame = _build_peak_frame(room_temp_c=19.5, floor_temp_c=20.0)
    store = PlanStore(persistence_path=None)
    plan = CentralPlanner.plan(
        frame=frame,
        current_dhw_temp=44.0,
        dhw_compressor_running=True,
        store=store,
        dhw_engine="daikin_first",
        min_lockout_saving_pct=10.0,
    )
    modes = [getattr(s.mode_code, "value", str(s.mode_code)) for s in plan.slots[:10]]
    # DHW finishes first, and because room is below 19.8°C, forced_off is NOT engaged afterwards either
    assert all(m != "forced_off" for m in modes)
