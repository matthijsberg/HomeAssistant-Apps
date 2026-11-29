"""
Unit & Integration Tests for Generic External HA Manual Override Detection
==========================================================================
Verifies:
  1. Tonight's exact forced_off scenario: overriding SG1 -> Automatisch in HA
     suppresses forced_off for the ENTIRE macro evening peak cluster (no new
     forced_off block re-planned 120m later!), while next morning's peak works.
  2. External override of advised_on (pre-heat) -> suppresses advised_on for full
     planned pre-heat block in both Layer 3 & Layer 4.
  3. External override of forced_on / max_on (DHW) -> suppresses forced DHW for
     full planned run window in both Layer 3 & Layer 4.
  4. External override of normal -> active HA mode (e.g. Geforceerd aan or
     Geforceerd uit) holds user choice until next planned active transition
     (capped at 150 min for manual Geforceerd uit); flipping back to Automatisch
     cancels the hold cleanly.
  5. Direct S10S/S11S relay flip (>10s after input_select) is also detected,
     while 3ms HA sync automation lag does NOT false-trigger.
  6. Persistence across container restarts (PersistentState disk reload).
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from layer1_data_collection.sanitizer import CleanTelemetryFrame, TelemetrySlot
from layer3_scheduling.central_planner import CentralPlanner
from layer3_scheduling.plan_store import PlanStore
from layer4_control.dispatch_state import PersistentState
from layer4_control.manual_override import (
    ManualOverrideManager,
    SG_S10S_ENTITY,
    SG_S11S_ENTITY,
    SG_SELECT_ENTITY,
    read_live_ha_option,
)

AMS = ZoneInfo("Europe/Amsterdam")


def _make_evening_and_morning_frame(start_dt: datetime, n: int = 96) -> CleanTelemetryFrame:
    slots = []
    for i in range(n):
        dt = start_dt + timedelta(minutes=15 * i)
        hr = dt.hour + dt.minute / 60.0
        # Evening peak 16:45 - 20:30 (€0.52 crest + €0.46 shoulder), morning peak 07:00 - 09:00 (€0.52)
        if 16.75 <= hr < 19.25:
            p = 0.52
        elif 19.25 <= hr < 20.50:
            p = 0.46
        elif 7.0 <= hr < 9.0:
            p = 0.52
        else:
            p = 0.26
        slots.append(
            TelemetrySlot(
                slot_idx=i,
                dt=dt,
                label=dt.strftime("%H:%M"),
                price_all_in=p,
                solar_kw=0.0,
                unallocated_kw=0.4,
                outdoor_temp_c=8.0,
                dhw_temp_c=48.0,
                room_temp_c=19.8,
                floor_temp_c=22.0,
                wind_speed_ms=2.0,
                solar_rad_w_m2=0.0,
            )
        )
    return CleanTelemetryFrame(
        timestamp=start_dt,
        is_fresh=True,
        freshness_age_seconds=0.0,
        resolution_minutes=15,
        slots=slots,
        metadata={"target_room_temp": 20.0, "thermostat_setpoint": 20.0},
        is_space_heating_enabled=True,
        is_dhw_enabled=True,
    )


def test_forced_off_override_suppresses_entire_evening_peak_and_allows_next_morning(tmp_path):
    state_file = tmp_path / "dispatch_state.json"
    state = PersistentState(state_file)
    mgr = ManualOverrideManager(state)
    store = PlanStore(persistence_path=None)

    t0 = datetime(2026, 11, 23, 16, 45, tzinfo=AMS)
    frame = _make_evening_and_morning_frame(t0, n=96)
    plan0 = CentralPlanner.plan(frame, current_dhw_temp=48.0, store=store, min_lockout_saving_pct=10.0)
    assert plan0.slots[0].mode_code.value == "forced_off"

    # Open HEMS dispatches forced_off at 16:45
    mgr.record_hems_dispatch("forced_off", plan0, plan0.slots[0], now_utc=t0.astimezone(timezone.utc))

    # At 17:24, user manually changes HA input_select to Automatisch
    t_ov = datetime(2026, 11, 23, 17, 25, tzinfo=AMS)
    ha_states = {
        SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t_ov.astimezone(timezone.utc).isoformat()},
        SG_S10S_ENTITY: {"state": "off", "last_changed": t_ov.astimezone(timezone.utc).isoformat()},
        SG_S11S_ENTITY: {"state": "off", "last_changed": t_ov.astimezone(timezone.utc).isoformat()},
    }
    ev = mgr.reconcile_external_state(ha_states, plan0, plan0.slots[2], now_utc=t_ov.astimezone(timezone.utc))
    assert ev is not None
    assert ev.overridden_mode == "forced_off"
    assert ev.user_option == "Automatisch"
    assert ev.hold_user_option is False
    # Must cover the full evening peak cluster (until 20:30 CET = 19:30 UTC)
    until_dt = datetime.fromisoformat(ev.until_iso).astimezone(AMS)
    assert until_dt >= datetime(2026, 11, 23, 20, 30, tzinfo=AMS)

    # Simulate container restart (reload from disk) + 120 minutes later (19:25 CET)!
    reloaded_mgr = ManualOverrideManager(PersistentState(state_file))
    t_late = datetime(2026, 11, 23, 19, 25, tzinfo=AMS)
    active_sups = reloaded_mgr.get_active_suppressions(t_late.astimezone(timezone.utc))
    assert len(active_sups) == 1

    # Re-plan at 19:25 CET (even with mins_since_last_lockout=120!): MUST NOT plan a second forced_off!
    frame_late = _make_evening_and_morning_frame(t_late, n=72)
    plan_late = CentralPlanner.plan(
        frame_late,
        current_dhw_temp=48.0,
        store=store,
        mins_since_last_lockout=120,
        suppressed_mode_windows=active_sups,
        min_lockout_saving_pct=10.0,
    )
    evening_forced_off = [
        s for s in plan_late.slots
        if datetime.fromisoformat(s.dt_iso).astimezone(AMS).date() == t_late.date()
        and s.mode_code.value == "forced_off"
    ]
    assert evening_forced_off == [], f"Unexpected evening forced_off slots after override: {evening_forced_off}"

    # Next morning's peak (07:00-09:00) MUST still be planned as forced_off!
    morning_forced_off = [
        s for s in plan_late.slots
        if datetime.fromisoformat(s.dt_iso).astimezone(AMS).date() > t_late.date()
        and s.mode_code.value == "forced_off"
    ]
    assert len(morning_forced_off) >= 4

    # Layer 4 dispatch guard also blocks forced_off at 19:25 and releases after 20:30
    eff_late, reason_late, hold_late = reloaded_mgr.apply_to_dispatch("forced_off", t_late.astimezone(timezone.utc))
    assert eff_late == "normal" and reason_late is not None and hold_late is False
    t_after = datetime(2026, 11, 23, 20, 35, tzinfo=AMS)
    eff_after, reason_after, _ = reloaded_mgr.apply_to_dispatch("forced_off", t_after.astimezone(timezone.utc))
    assert eff_after == "forced_off" and reason_after is None


def test_advised_on_and_forced_on_overrides_suppress_in_layer3_and_layer4():
    state = PersistentState(None)
    mgr = ManualOverrideManager(state)
    t0 = datetime(2026, 11, 23, 13, 0, tzinfo=AMS)

    class _FakeSlot:
        def __init__(self, idx, dt, mode):
            self.slot_idx = idx
            self.dt_iso = dt.isoformat()
            self.mode_code = mode

    class _FakePlan:
        def __init__(self, slots):
            self.resolution_mins = 15
            self.slots = slots
            self.dynamic_peaks = []

    # Case A: advised_on planned 13:00-14:00 (4 slots), overridden at 13:15
    slots_pre = [_FakeSlot(i, t0 + timedelta(minutes=15 * i), "advised_on" if i < 4 else "normal") for i in range(8)]
    plan_pre = _FakePlan(slots_pre)
    mgr.record_hems_dispatch("advised_on", plan_pre, slots_pre[0], now_utc=t0.astimezone(timezone.utc))

    t1 = t0 + timedelta(minutes=15)
    ev_pre = mgr.reconcile_external_state(
        {SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t1.astimezone(timezone.utc).isoformat()}},
        plan_pre, slots_pre[1], now_utc=t1.astimezone(timezone.utc),
    )
    assert ev_pre is not None
    assert ev_pre.overridden_mode == "advised_on"
    assert datetime.fromisoformat(ev_pre.until_iso).astimezone(AMS) == t0 + timedelta(hours=1)
    mode_eff, _, _ = mgr.apply_to_dispatch("advised_on", (t0 + timedelta(minutes=30)).astimezone(timezone.utc))
    assert mode_eff == "normal"

    # Case B: forced_on (DHW) planned 15:00-16:00, overridden at 15:10 -> suppresses BOTH forced_on & max_on
    t2 = datetime(2026, 11, 23, 15, 0, tzinfo=AMS)
    slots_dhw = [_FakeSlot(i, t2 + timedelta(minutes=15 * i), "forced_on" if i < 4 else "normal") for i in range(8)]
    plan_dhw = _FakePlan(slots_dhw)
    mgr.record_hems_dispatch("forced_on", plan_dhw, slots_dhw[0], now_utc=t2.astimezone(timezone.utc))
    t2_ov = t2 + timedelta(minutes=10)
    ev_dhw = mgr.reconcile_external_state(
        {SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t2_ov.astimezone(timezone.utc).isoformat()}},
        plan_dhw, slots_dhw[0], now_utc=t2_ov.astimezone(timezone.utc),
    )
    assert ev_dhw is not None
    assert set(ev_dhw.suppressed_modes) == {"forced_on", "max_on"}
    assert mgr.apply_to_dispatch("forced_on", (t2 + timedelta(minutes=30)).astimezone(timezone.utc))[0] == "normal"
    assert mgr.apply_to_dispatch("max_on", (t2 + timedelta(minutes=30)).astimezone(timezone.utc))[0] == "normal"


def test_normal_overridden_to_active_user_hold_and_manual_cancel():
    state = PersistentState(None)
    mgr = ManualOverrideManager(state)
    t0 = datetime(2026, 11, 23, 14, 0, tzinfo=AMS)

    class _S:
        def __init__(self, idx, dt, mode):
            self.slot_idx = idx
            self.dt_iso = dt.isoformat()
            self.mode_code = mode

    class _P:
        def __init__(self, slots):
            self.resolution_mins = 15
            self.slots = slots
            self.dynamic_peaks = []

    # Plan: normal 14:00-16:00, forced_off 16:00-18:00
    slots = [_S(i, t0 + timedelta(minutes=15 * i), "normal" if i < 8 else "forced_off") for i in range(16)]
    plan = _P(slots)
    mgr.record_hems_dispatch("normal", plan, slots[0], now_utc=t0.astimezone(timezone.utc))

    # User manually turns on Geforceerd aan at 14:15
    t1 = t0 + timedelta(minutes=15)
    ev = mgr.reconcile_external_state(
        {SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t1.astimezone(timezone.utc).isoformat()}},
        plan, slots[1], now_utc=t1.astimezone(timezone.utc),
    )
    assert ev is not None
    assert ev.hold_user_option is True
    assert datetime.fromisoformat(ev.until_iso).astimezone(AMS) == t0 + timedelta(hours=2)

    # While plan says normal (14:30), hold keeps forced_on
    eff, _, is_hold = mgr.apply_to_dispatch("normal", (t0 + timedelta(minutes=30)).astimezone(timezone.utc))
    assert eff == "forced_on" and is_hold is True

    # User switches back to Automatisch at 14:45 -> hold cancelled cleanly
    t2 = t0 + timedelta(minutes=45)
    mgr.reconcile_external_state(
        {SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t2.astimezone(timezone.utc).isoformat()}},
        plan, slots[3], now_utc=t2.astimezone(timezone.utc),
    )
    assert mgr.get_active_suppressions(t2.astimezone(timezone.utc)) == []


def test_direct_relay_flip_detected_and_sync_lag_ignored():
    t_sel = datetime(2026, 11, 23, 18, 0, 0, tzinfo=timezone.utc)
    # 3ms sync lag -> still trust input_select
    states_lag = {
        SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t_sel.isoformat()},
        SG_S10S_ENTITY: {"state": "off", "last_changed": (t_sel + timedelta(milliseconds=3)).isoformat()},
        SG_S11S_ENTITY: {"state": "on", "last_changed": (t_sel + timedelta(milliseconds=3)).isoformat()},
    }
    assert read_live_ha_option(states_lag) == "Automatisch"

    # Relay flipped manually 30s later -> trust physical relay state!
    states_flip = {
        SG_SELECT_ENTITY: {"state": "Geforceerd uit", "last_changed": t_sel.isoformat()},
        SG_S10S_ENTITY: {"state": "off", "last_changed": (t_sel + timedelta(seconds=30)).isoformat()},
        SG_S11S_ENTITY: {"state": "off", "last_changed": (t_sel + timedelta(seconds=30)).isoformat()},
    }
    assert read_live_ha_option(states_flip) == "Automatisch"
