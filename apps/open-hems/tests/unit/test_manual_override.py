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
    CV_MASTER_ENTITY,
    ManualOverrideManager,
    SG_S10S_ENTITY,
    SG_S11S_ENTITY,
    SG_SELECT_ENTITY,
    extract_external_hold_entities,
    get_active_external_holds,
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

    # Start at 18:00 CET inside the economically optimal evening lockout crest (18:00-20:30)
    t0 = datetime(2026, 11, 23, 18, 0, tzinfo=AMS)
    frame = _make_evening_and_morning_frame(t0, n=96)
    plan0 = CentralPlanner.plan(frame, current_dhw_temp=48.0, store=store, min_lockout_saving_pct=10.0)
    assert plan0.slots[0].mode_code.value == "forced_off"

    # Open HEMS dispatches forced_off at 18:00
    mgr.record_hems_dispatch("forced_off", plan0, plan0.slots[0], now_utc=t0.astimezone(timezone.utc))

    # At 18:25, user manually changes HA input_select to Automatisch
    t_ov = datetime(2026, 11, 23, 18, 25, tzinfo=AMS)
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


def test_extract_external_hold_entities_generic_and_deduplicated():
    assert extract_external_hold_entities(None) == []
    assert extract_external_hold_entities({}) == []
    cfg = {
        "manual_override": {
            "hold_entities": ["input_boolean.ext_hold_a", "  input_boolean.ext_hold_b  ", ""]
        },
        "dhw_boiler": {
            "manual_hold_entities": ["input_boolean.ext_hold_b", "input_boolean.ext_hold_c"]
        },
    }
    assert extract_external_hold_entities(cfg) == [
        "input_boolean.ext_hold_a",
        "input_boolean.ext_hold_b",
        "input_boolean.ext_hold_c",
    ]
    assert get_active_external_holds(
        {
            "input_boolean.ext_hold_a": {"state": "off"},
            "input_boolean.ext_hold_b": {"state": "on"},
        },
        extract_external_hold_entities(cfg),
    ) == ["input_boolean.ext_hold_b"]


def test_external_hold_during_active_hems_dhw_run_and_clean_release(tmp_path):
    """
    Regression test for the 2026-12-05 collision:
      1. Open HEMS is mid-50 °C DHW run (SG4 'Geforceerd aan', cv_forced_off_by_hems=True).
      2. User starts a manual 60 °C DHW boost while SG is ALREADY 'Geforceerd aan'.
      3. External hold pauses Open HEMS cleanly (no 50 °C auto-release) across ticks & restarts.
      4. When the manual boost finishes at 59.5 °C (HA sets SG -> 'Automatisch', CV -> 'on',
         hold boolean -> 'off'), Open HEMS adopts 'Automatisch', clears cv_forced_off_by_hems,
         and does NOT trigger a false external override.
    """
    state_file = tmp_path / "dispatch_state.json"
    state = PersistentState(state_file)
    state.set("cv_forced_off_by_hems", True)
    mgr = ManualOverrideManager(state)
    hold_cfg = ["input_boolean.manual_dhw_60c", "input_boolean.manual_dhw_setpoint"]

    t0 = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)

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

    slots = [_S(i, t0 + timedelta(minutes=15 * i), "forced_on" if i < 3 else "normal") for i in range(8)]
    plan = _P(slots)
    mgr.record_hems_dispatch("forced_on", plan, slots[0], now_utc=t0)

    # At 12:22 UTC, user flips manual 60C boolean ON while SG is ALREADY 'Geforceerd aan'
    t_press = datetime(2026, 12, 5, 12, 22, tzinfo=timezone.utc)
    states_hold = {
        SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t0.isoformat()},
        SG_S10S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
        SG_S11S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
        CV_MASTER_ENTITY: {"state": "off", "last_changed": t0.isoformat()},
        "input_boolean.manual_dhw_60c": {"state": "on", "last_changed": t_press.isoformat()},
        "input_boolean.manual_dhw_setpoint": {"state": "off", "last_changed": t0.isoformat()},
    }
    active, entered, entities = mgr.reconcile_external_hold(states_hold, hold_cfg, now_utc=t_press)
    assert active is True and entered is True and entities == ["input_boolean.manual_dhw_60c"]

    # Next tick (after container restart reload): still held, newly_entered=False (no log spam)
    reloaded = ManualOverrideManager(PersistentState(state_file))
    snap = reloaded.get_status_snapshot(t_press + timedelta(minutes=23))
    assert snap["external_hold_active"] is True
    assert snap["external_hold_entities"] == ["input_boolean.manual_dhw_60c"]
    active2, entered2, _ = reloaded.reconcile_external_hold(states_hold, hold_cfg, now_utc=t_press + timedelta(minutes=23))
    assert active2 is True and entered2 is False

    # Manual boost finishes at 59.5C: HA reverts SG to Automatisch, restores CV ON, turns boolean OFF
    t_done = datetime(2026, 12, 5, 13, 10, tzinfo=timezone.utc)
    states_done = {
        SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t_done.isoformat()},
        SG_S10S_ENTITY: {"state": "off", "last_changed": t_done.isoformat()},
        SG_S11S_ENTITY: {"state": "off", "last_changed": t_done.isoformat()},
        CV_MASTER_ENTITY: {"state": "on", "last_changed": t_done.isoformat()},
        "input_boolean.manual_dhw_60c": {"state": "off", "last_changed": t_done.isoformat()},
        "input_boolean.manual_dhw_setpoint": {"state": "off", "last_changed": t0.isoformat()},
    }
    active3, entered3, entities3 = reloaded.reconcile_external_hold(states_done, hold_cfg, now_utc=t_done)
    assert active3 is False and entered3 is False and entities3 == []
    assert reloaded.get_status_snapshot(t_done)["external_hold_active"] is False
    # CV ownership flag cleared because HA already restored CV master ON
    assert PersistentState(state_file).get("cv_forced_off_by_hems") is False
    # Subsequent external override check must NOT fire a false override
    ev = reloaded.reconcile_external_state(states_done, plan, slots[4], now_utc=t_done)
    assert ev is None


def test_external_hold_preserves_cv_ownership_if_cv_still_off_on_exit(tmp_path):
    state = PersistentState(tmp_path / "dispatch_state.json")
    state.set("cv_forced_off_by_hems", True)
    mgr = ManualOverrideManager(state)
    hold_cfg = ["input_boolean.manual_dhw_60c"]
    t0 = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)

    mgr.reconcile_external_hold(
        {
            SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t0.isoformat()},
            CV_MASTER_ENTITY: {"state": "off", "last_changed": t0.isoformat()},
            "input_boolean.manual_dhw_60c": {"state": "on", "last_changed": t0.isoformat()},
        },
        hold_cfg,
        now_utc=t0,
    )
    # Hold exits while CV is STILL off -> cv_forced_off_by_hems must stay True so HEMS restores it safely
    mgr.reconcile_external_hold(
        {
            SG_SELECT_ENTITY: {"state": "Automatisch", "last_changed": t0.isoformat()},
            CV_MASTER_ENTITY: {"state": "off", "last_changed": t0.isoformat()},
            "input_boolean.manual_dhw_60c": {"state": "off", "last_changed": t0.isoformat()},
        },
        hold_cfg,
        now_utc=t0 + timedelta(minutes=10),
    )
    assert state.get("cv_forced_off_by_hems") is True
