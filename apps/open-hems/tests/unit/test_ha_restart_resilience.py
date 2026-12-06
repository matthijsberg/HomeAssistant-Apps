"""
Regression Suite: Home Assistant Restart / Upgrade Resilience (2026-11-27 Incident)
===================================================================================
Reproduces and prevents the exact chain of events from 2026-11-27 08:08–10:10 CET
when a Home Assistant container upgrade ran mid-DHW run:
  1. HA Core /api/config lifecycle check blocks partial boot snapshots while STARTING.
  2. Partial entity snapshot gate skips dispatch ticks (up to 5 min) when critical
     entities (tank_temp, cv_master, S10S, S11S, input_select) are missing/unavailable.
  3. ManualOverrideManager detects HA boot clusters & honors post-HA-restart re-sync
     grace (90 s) instead of recording false manual overrides (and fake 120-min SG4 holds).
  4. Daikin HA actuator enforces atomic CV pre-check (never half-writes input_select when
     CV restore is impossible) and actively reconciles stuck S10S/S11S relays on force_resync.
  5. DhwRunSupervisor holds an already in-flight 50 °C run across brief (<= 3 min)
     transient tank_temp=None dropouts without ever arming new runs blind.
"""

import io
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from daemon import HemsBackgroundCollector
from integrations.homeassistant.client import (
    CV_FORCED_OFF_KEY,
    check_dispatch_entities_ready,
    check_ha_core_running,
    make_daikin_ha_actuator,
)
from layer3_scheduling.plan_store import PlanStore
from layer4_control.dhw_run_supervisor import DhwRunSupervisor
from layer4_control.dispatch_state import PersistentState
from layer4_control.manual_override import (
    ManualOverrideManager,
    SG_S10S_ENTITY,
    SG_S11S_ENTITY,
    SG_SELECT_ENTITY,
    detect_ha_boot_cluster,
)

AMS = ZoneInfo("Europe/Amsterdam")


def _full_ready_states(
    ts_utc: datetime,
    *,
    sg_opt: str = "Geforceerd aan",
    s10s: str = "on",
    s11s: str = "on",
    cv_master: str = "off",
    tank_temp: str = "45.9",
    non_sg_changed_at: datetime | None = None,
) -> dict:
    sg_ts = ts_utc.isoformat()
    other_ts = (non_sg_changed_at or ts_utc).isoformat()
    return {
        SG_SELECT_ENTITY: {"state": sg_opt, "last_changed": sg_ts},
        SG_S10S_ENTITY: {"state": s10s, "last_changed": sg_ts},
        SG_S11S_ENTITY: {"state": s11s, "last_changed": sg_ts},
        "switch.hc_mode_altherma_on": {"state": cv_master, "last_changed": other_ts},
        "sensor.hc_dhw_temperature_r5t_dhw_tank": {"state": tank_temp, "last_changed": other_ts},
        "sensor.warmtepomp_power": {"state": "2200.0", "last_changed": other_ts},
        "binary_sensor.hc_dhw_valve_dhw_tank": {"state": "on", "last_changed": other_ts},
        "binary_sensor.hc_dhw_dhw": {"state": "on", "last_changed": other_ts},
        "climate.hc_dhw_dhw_setpoint": {
            "state": "heat",
            "attributes": {"temperature": 48.0},
            "last_changed": other_ts,
        },
        "sensor.hc_dhw_dhw_setpoint": {"state": "48.0", "last_changed": other_ts},
        "climate.woonkamer_climate_daikin": {
            "state": "heat",
            "attributes": {"current_temperature": 20.1},
            "last_changed": other_ts,
        },
        "climate.hc_room_room_heating": {
            "state": "heat",
            "attributes": {"temperature": 20.0},
            "last_changed": other_ts,
        },
    }


def test_check_ha_core_running_blocks_starting_and_allows_running():
    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

    with patch("urllib.request.urlopen", return_value=_FakeResp(json.dumps({"state": "STARTING"}).encode())):
        ok, st = check_ha_core_running("https://172.30.32.1:8123", "tok", None)
        assert ok is False and st == "STARTING"

    with patch("urllib.request.urlopen", return_value=_FakeResp(json.dumps({"state": "STOPPING"}).encode())):
        ok, st = check_ha_core_running("https://172.30.32.1:8123", "tok", None)
        assert ok is False and st == "STOPPING"

    with patch("urllib.request.urlopen", return_value=_FakeResp(json.dumps({"state": "RUNNING"}).encode())):
        ok, st = check_ha_core_running("https://172.30.32.1:8123", "tok", None)
        assert ok is True and st == "RUNNING"


def test_check_dispatch_entities_ready_catches_partial_ha_boot_snapshot():
    t0 = datetime(2026, 11, 27, 7, 8, 4, tzinfo=timezone.utc)
    # Exact 08:08:04 partial snapshot: input_select loaded, MQTT/P1P2 entities still missing
    partial = {
        SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t0.isoformat()},
        SG_S10S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
        SG_S11S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
    }
    ready, missing = check_dispatch_entities_ready(partial)
    assert ready is False
    assert "cv_master=missing" in missing
    assert "tank_temp=missing" in missing

    # Unavailable tank temp or cv_master also flagged
    unavail = _full_ready_states(t0)
    unavail["switch.hc_mode_altherma_on"]["state"] = "unavailable"
    ready_u, missing_u = check_dispatch_entities_ready(unavail)
    assert ready_u is False
    assert "cv_master=unavailable" in missing_u

    # Complete snapshot passes
    full = _full_ready_states(t0)
    ready_ok, missing_ok = check_dispatch_entities_ready(full)
    assert ready_ok is True and missing_ok == []


def test_ha_boot_cluster_auto_detection_suppresses_false_override_but_preserves_real_overrides():
    state = PersistentState(None)
    mgr = ManualOverrideManager(state)
    t_dispatch = datetime(2026, 11, 27, 6, 46, 55, tzinfo=timezone.utc)
    t_boot = datetime(2026, 11, 27, 7, 8, 10, tzinfo=timezone.utc)
    t_check = datetime(2026, 11, 27, 7, 9, 5, tzinfo=timezone.utc)

    class _S:
        def __init__(self, dt, mode):
            self.slot_idx = 0
            self.dt_iso = dt.isoformat()
            self.mode_code = mode

    class _P:
        def __init__(self, slots):
            self.resolution_mins = 15
            self.slots = slots
            self.dynamic_peaks = []

    slots = [_S(t_dispatch + timedelta(minutes=15 * i), "forced_on" if i < 4 else "normal") for i in range(8)]
    plan = _P(slots)
    mgr.record_hems_dispatch("forced_on", plan, slots[0], now_utc=t_dispatch)

    # Boot wave: all core entities changed within 2 seconds at 08:08:10 CET, input_select says Automatisch
    boot_states = _full_ready_states(t_boot, sg_opt="Automatisch", s10s="on", s11s="on", cv_master="off")
    assert detect_ha_boot_cluster(boot_states, t_check) is not None
    ev_boot = mgr.reconcile_external_state(boot_states, plan, slots[1], now_utc=t_check)
    assert ev_boot is None
    assert mgr.is_in_ha_restart_grace(t_check) is True
    assert mgr.get_active_suppressions(t_check) == []

    # 10 minutes later (well past 90s grace), genuine manual flip by user: ONLY SG entities changed!
    t_manual = t_boot + timedelta(minutes=10)
    manual_states = _full_ready_states(
        t_manual,
        sg_opt="Automatisch",
        s10s="off",
        s11s="off",
        cv_master="off",
        non_sg_changed_at=t_boot,  # non-SG entities changed 10 min ago
    )
    assert detect_ha_boot_cluster(manual_states, t_manual + timedelta(seconds=5)) is None
    ev_real = mgr.reconcile_external_state(manual_states, plan, slots[1], now_utc=t_manual + timedelta(seconds=5))
    assert ev_real is not None
    assert ev_real.overridden_option == "Geforceerd aan"
    assert ev_real.user_option == "Automatisch"


def test_actuator_atomic_cv_precheck_and_force_resync_stuck_relays():
    t0 = datetime(2026, 11, 27, 7, 8, 4, tzinfo=timezone.utc)

    # Case 1: Leaving SG4 while Open HEMS owns CV_FORCED_OFF_KEY, but cv_master is missing/unavailable
    # MUST abort BEFORE calling input_select.select_option (no partial state drift!)
    st_atomic = PersistentState(None)
    st_atomic.set(CV_FORCED_OFF_KEY, True)
    st_atomic.set("last_dispatched_smart_grid_option", "Geforceerd aan")
    partial_states = {
        SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t0.isoformat()},
        SG_S10S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
        SG_S11S_ENTITY: {"state": "on", "last_changed": t0.isoformat()},
    }
    service_calls = []
    with patch("integrations.homeassistant.client.call_ha_service", side_effect=lambda d, s, data: service_calls.append((d, s, data)) or True):
        act = make_daikin_ha_actuator(states_map=partial_states, dispatch_state=st_atomic)
        res = act.execute_mode("normal", current_cv_switch_state=False, target_temp=48.0)
    assert res.success is False
    assert service_calls == [], f"Expected zero partial writes before CV pre-check failure, got {service_calls}"
    assert st_atomic.get("last_dispatched_smart_grid_option") == "Geforceerd aan"

    # Case 2: Post-HA-restart force_resync=True when input_select='Automatisch' but S10S=on & S11S=on (stuck SG4!)
    st_resync = PersistentState(None)
    st_resync.set(CV_FORCED_OFF_KEY, True)
    st_resync.set("last_dispatched_smart_grid_option", "Automatisch")
    desync_states = _full_ready_states(t0, sg_opt="Automatisch", s10s="on", s11s="on", cv_master="off")
    resync_calls = []
    with patch("integrations.homeassistant.client.call_ha_service", side_effect=lambda d, s, data: resync_calls.append((d, s, data)) or True):
        act2 = make_daikin_ha_actuator(states_map=desync_states, dispatch_state=st_resync, force_resync=True)
        res2 = act2.execute_mode("normal", current_cv_switch_state=False, target_temp=48.0)
    assert res2.success is True
    assert ("switch", "turn_off", {"entity_id": SG_S10S_ENTITY}) in resync_calls
    assert ("switch", "turn_off", {"entity_id": SG_S11S_ENTITY}) in resync_calls
    assert ("switch", "turn_on", {"entity_id": "switch.hc_mode_altherma_on"}) in resync_calls


def test_dhw_run_supervisor_transient_unknown_temp_grace():
    store = PlanStore(persistence_path=None)
    sup = DhwRunSupervisor.from_config(store, {})
    assert sup.unknown_temp_grace_min == 3.0
    t0 = datetime(2026, 11, 27, 6, 46, tzinfo=timezone.utc)

    # Never arm a NEW forced run when tank_temp_c is None
    d_new = sup.decide("forced_on", 50.0, None, now=t0)
    assert d_new.mode == "normal" and d_new.in_flight_action == "none"

    # Arm a real 50 C run
    d_arm = sup.decide("forced_on", 50.0, 38.0, now=t0, dhw_heating_observed=True)
    assert (d_arm.mode, d_arm.target_temp_c, d_arm.in_flight_action) == ("forced_on", 50.0, "armed")

    # Transient 1-2 min dropout (e.g. HA/MQTT restart): holds the 50 C commitment!
    d_drop1 = sup.decide("advised_off", None, None, now=t0 + timedelta(minutes=20))
    assert (d_drop1.mode, d_drop1.target_temp_c, d_drop1.in_flight_action) == ("forced_on", 50.0, "continued")
    d_drop2 = sup.decide("advised_off", None, None, now=t0 + timedelta(minutes=22))
    assert (d_drop2.mode, d_drop2.target_temp_c, d_drop2.in_flight_action) == ("forced_on", 50.0, "continued")

    # Sensor returns at 46 C -> keeps heating toward 50 C, then releases cleanly at 50 C
    d_back = sup.decide("advised_off", None, 46.0, now=t0 + timedelta(minutes=23), dhw_heating_observed=True)
    assert (d_back.mode, d_back.target_temp_c, d_back.in_flight_action) == ("forced_on", 50.0, "continued")
    d_done = sup.decide("advised_off", None, 50.0, now=t0 + timedelta(minutes=35), dhw_heating_observed=True)
    assert d_done.mode == "advised_off" and d_done.in_flight_action == "cleared"

    # Sustained >= 3 min dropout DOES clear the run safely (never heats blind indefinitely)
    sup.decide("forced_on", 50.0, 42.0, now=t0 + timedelta(minutes=60), dhw_heating_observed=True)
    sup.decide("forced_on", 50.0, None, now=t0 + timedelta(minutes=65))
    d_clear = sup.decide("forced_on", 50.0, None, now=t0 + timedelta(minutes=68))
    assert (d_clear.mode, d_clear.in_flight_action) == ("normal", "cleared")
    assert store.get_in_flight_run() is None


def test_e2e_replay_2026_11_27_ha_upgrade_never_heats_to_60c(tmp_path):
    """
    Full replay of 2026-11-27 07:46 -> 08:08 (HA upgrade) -> 08:09 -> 08:10 -> 08:25 CET:
    Verifies zero false manual overrides, preserved 50 °C stop commitment, and clean release
    to SG2 at 50 °C instead of a 2-hour fake SG4 hold to 60 °C.
    """
    state_file = tmp_path / "dispatch_state.json"
    st = PersistentState(state_file)
    store = PlanStore(persistence_path=None)
    sup = DhwRunSupervisor.from_config(store, {})
    collector = HemsBackgroundCollector()

    t_start = datetime(2026, 11, 27, 6, 46, 51, tzinfo=timezone.utc)   # 07:46:51 CET
    t_upgrade = datetime(2026, 11, 27, 7, 8, 4, tzinfo=timezone.utc)   # 08:08:04 CET (partial boot)
    t_boot_done = datetime(2026, 11, 27, 7, 8, 10, tzinfo=timezone.utc)
    t_tick1 = datetime(2026, 11, 27, 7, 9, 5, tzinfo=timezone.utc)     # 08:09:05 CET
    t_tick2 = datetime(2026, 11, 27, 7, 10, 8, tzinfo=timezone.utc)    # 08:10:08 CET
    t_done = datetime(2026, 11, 27, 7, 25, 0, tzinfo=timezone.utc)     # 08:25:00 CET (50 °C reached)

    # Pre-arm the 07:46:51 50 °C DHW run (as happened after the morning shower dip to 38.0 °C)
    sup.decide("forced_on", 50.0, 38.0, now=t_start, dhw_heating_observed=True)
    st.set(CV_FORCED_OFF_KEY, True)
    st.set("last_dispatched_smart_grid_option", "Geforceerd aan")
    mgr = ManualOverrideManager(st)

    class _Slot:
        def __init__(self, idx, dt, mode):
            self.slot_idx = idx
            self.dt_iso = dt.isoformat()
            self.time_label = dt.astimezone(AMS).strftime("%H:%M")
            self.mode_code = mode
            self.target_temp_c = None

    class _Plan:
        def __init__(self, base_dt):
            self.generated_at = base_dt.isoformat()
            self.resolution_mins = 15
            self.metadata = {"dhw_engine": "daikin_first"}
            self.dynamic_peaks = []
            self.slots = [_Slot(i, base_dt + timedelta(minutes=15 * i), "advised_off") for i in range(16)]

    plan = _Plan(datetime(2026, 11, 27, 6, 45, 0, tzinfo=timezone.utc))
    mgr.record_hems_dispatch("forced_on", plan, plan.slots[0], now_utc=t_start)

    ha_calls = []

    def _run_tick(now_dt, states_snapshot):
        class _FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_dt.astimezone(tz) if tz else now_dt

        with (
            patch("daemon.datetime", _FakeDT),
            patch("daemon.get_dispatch_state", return_value=st),
            patch("daemon.DHW_SUPERVISOR", sup),
            patch("daemon.ensure_active_canonical_plan", return_value=plan),
            patch("daemon.get_ha_states_map", return_value=states_snapshot),
            patch("daemon.push_ha_state", return_value=True),
            patch("daemon.write_hems_annotation"),
            patch("daemon.DecisionAuditLogger.log_decision"),
            patch("daemon.time.sleep"),
            patch("integrations.homeassistant.client.time.sleep"),
            patch("integrations.homeassistant.client.get_ha_states_map", return_value=states_snapshot),
            patch(
                "integrations.homeassistant.client.call_ha_service",
                side_effect=lambda d, s, data: ha_calls.append((now_dt, d, s, data)) or True,
            ),
        ):
            collector.execute_live_dispatch()

    # 1. 08:08:04 CET: Partial HA boot snapshot -> MUST skip tick, keep 50 °C in-flight run, 0 writes
    partial_0808 = {
        SG_SELECT_ENTITY: {"state": "Geforceerd aan", "last_changed": t_upgrade.isoformat()},
        SG_S10S_ENTITY: {"state": "on", "last_changed": t_upgrade.isoformat()},
        SG_S11S_ENTITY: {"state": "on", "last_changed": t_upgrade.isoformat()},
    }
    _run_tick(t_upgrade, partial_0808)
    assert store.get_in_flight_run(now=t_upgrade) is not None
    assert ha_calls == []
    assert mgr.is_in_ha_restart_grace(t_upgrade) is True

    # 2. 08:09:05 CET: HA booted with desynced input_select=Automatisch & S10S/S11S=on/on, tank=45.9 °C
    #    MUST NOT log false override; MUST continue 50 °C run & re-align input_select to Geforceerd aan
    boot_0809 = _full_ready_states(
        t_boot_done, sg_opt="Automatisch", s10s="on", s11s="on", cv_master="off", tank_temp="45.9"
    )
    _run_tick(t_tick1, boot_0809)
    assert mgr.get_active_suppressions(t_tick1) == []
    assert store.get_in_flight_run(now=t_tick1) is not None
    assert any(
        d == "input_select" and data.get("option") == "Geforceerd aan"
        for _, d, _, data in ha_calls
    )

    # 3. 08:10:08 CET: Both input_select and relays aligned on SG4, tank=47.5 °C -> ZERO fake 120m user hold!
    aligned_0810 = _full_ready_states(
        t_tick1,
        sg_opt="Geforceerd aan",
        s10s="on",
        s11s="on",
        cv_master="off",
        tank_temp="47.5",
        non_sg_changed_at=t_boot_done,
    )
    _run_tick(t_tick2, aligned_0810)
    assert mgr.get_active_suppressions(t_tick2) == []

    # 4. 08:25:00 CET: Tank reaches 50.0 °C -> cleanly releases SG4 to Automatisch (SG2) & restores CV!
    done_0825 = _full_ready_states(
        t_tick1,
        sg_opt="Geforceerd aan",
        s10s="on",
        s11s="on",
        cv_master="off",
        tank_temp="50.0",
        non_sg_changed_at=t_boot_done,
    )
    ha_calls.clear()
    _run_tick(t_done, done_0825)
    assert store.get_in_flight_run(now=t_done) is None
    assert any(d == "input_select" and data.get("option") == "Automatisch" for _, d, _, data in ha_calls)
    assert any(d == "switch" and s == "turn_on" and data.get("entity_id") == "switch.hc_mode_altherma_on" for _, d, s, data in ha_calls)
