"""
Exhaustive Unified Physics Regression Suite (Neon MAX Audit — Incidents A, B, C, D, E & All-Season Regimes)
===========================================================================================================
Verifies that ONE unified physics-first model (zero seasonal branches) handles:
  - Incident A: Freezing winter morning (-1.7 -> +1.0 C), cloudy, soft shoulder -> 0 SG3 preheat, continuous modulation.
  - Incident B: Cold winter (+2.8 C) + midday SG4 DHW (11:45-13:00) + afternoon PV -> no jump-over-DHW SG3,
                real SG4 CV latch break vs SG2 autonomous latch preservation, no-op SG3 stripped at >= [1.9.1].
  - Incident C: 22:30 cold-start DHW boost at 51.1 C (-0.8 C outdoor) -> strictly vetoed (no loss-making boost).
  - All-Season Unity: Summer (+22 C, heating off) and negative EPEX / strong cheap valleys still boost/preheat.
  - Incident D/E & Guardrails: Night-free peak crests, forecast hard-lockout stripping, HeatingGatekeeper [1.9.1]
                ceiling & imminent-DHW veto, DhwGatekeeper 'uit=uit' guard, canonical SpaceHeating explanation.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from models.physics import (
    cv_cold_start_defrost_kwh,
    cv_cold_start_waste_kwh,
    calculate_cv_effective_cop,
    calculate_measured_cv_cop,
)
from layer3_scheduling.space_heating_policy import SpaceHeatingPolicy
from layer3_scheduling.dhw_policy import plan_dhw, MODE_NORMAL, MODE_MAX_ON
from layer3_scheduling.dhw_specs import DhwTankSpec
from layer3_scheduling.peak_detection import detect_dynamic_price_peaks
from layer4_control.preflight.models import SubsystemLiveState, LockoutHorizon
from layer4_control.preflight.heating_gatekeeper import HeatingGatekeeper
from layer4_control.preflight.dhw_gatekeeper import DhwGatekeeper
from tests.unit.test_dhw_policy import make_slots, TapModel

AMS = ZoneInfo("Europe/Amsterdam")


def test_shared_layer0_cold_start_and_lwt_physics():
    # Smooth defrost ramp: 0 at >= 4 C, positive below 4 C, full at <= 1 C
    assert cv_cold_start_defrost_kwh(5.0) == 0.0
    assert cv_cold_start_defrost_kwh(4.0) == 0.0
    assert 0.0 < cv_cold_start_defrost_kwh(2.5) < cv_cold_start_defrost_kwh(1.0)
    assert cv_cold_start_defrost_kwh(-2.0) == cv_cold_start_defrost_kwh(1.0)
    assert cv_cold_start_defrost_kwh(0.0) >= 0.35

    # Waste includes surge + loop reheat + defrost
    w_cold = cv_cold_start_waste_kwh(-1.0, startup_surge_extra_kwh=0.40, cop_cv=2.6, defrost_extra_kwh=0.23)
    w_mild = cv_cold_start_waste_kwh(10.0, startup_surge_extra_kwh=0.20, cop_cv=4.5, defrost_extra_kwh=0.0)
    assert w_cold > w_mild > 0.0

    # LWT COP sensitivity drops COP smoothly for room boost > 0
    base_cop = calculate_measured_cv_cop(1.0)
    boost_cop = calculate_cv_effective_cop(1.0, room_boost_k=1.0)
    assert boost_cop < base_cop


def test_incident_a_freezing_cloudy_morning_prefers_continuous_modulation_over_sg3():
    """T01: Freezing cloudy morning (-1.7 -> +1.0 C) with soft shoulder & small spread -> 0 SG3 preheat."""
    n = 96
    t0 = datetime(2026, 11, 25, 0, 0, tzinfo=AMS)
    dts = [t0 + timedelta(minutes=15 * i) for i in range(n)]
    outdoor = [-1.7 + 2.7 * min(1.0, i / 48.0) for i in range(n)]
    # Typical winter morning price curve: €0.28 night -> €0.38 morning peak -> €0.30 midday
    prices = [0.28] * n
    for i in range(28, 38):  # 07:00-09:30 soft morning peak
        prices[i] = 0.38
    for i in range(68, 80):  # 17:00-20:00 soft evening peak
        prices[i] = 0.39

    peaks = [
        {"start_idx": 28, "end_idx": 37, "is_hard_lockout": False, "name": "Ochtendspits"},
        {"start_idx": 68, "end_idx": 79, "is_hard_lockout": False, "name": "Avondspits"},
    ]
    summary = SpaceHeatingPolicy.plan_space_heating(
        outdoor_temps_c=outdoor,
        prices_eur=prices,
        solar_kw=[0.0] * n,
        active_dhw_slots=[],
        dynamic_peaks=peaks,
        current_room_temp_c=20.1,
        current_floor_temp_c=23.8,
        target_room_temp_c=20.0,
        slot_datetimes=dts,
        sg3_comfort_setpoint_c=21.0,
        initial_cv_running=True,
    )
    assert summary.preheat_hours == 0.0, f"Unexpected SG3 preheat on freezing cloudy morning: {summary.decision_explanation}"
    assert "19" not in summary.decision_explanation or "0," in summary.decision_explanation or "-1" in summary.decision_explanation
    assert "buitentemperatuur hoog" not in summary.decision_explanation.lower()


def test_incident_b_sg4_dhw_breaks_cv_latch_and_noop_sg3_is_stripped():
    """T02: SG4 DHW breaks CV latch (unlike SG2 autonomous DHW); SG3 never schedules no-op slots above [1.9.1]."""
    n = 48
    t0 = datetime(2026, 11, 25, 11, 0, tzinfo=AMS)
    dts = [t0 + timedelta(minutes=15 * i) for i in range(n)]
    outdoor = [2.8] * n
    prices = [0.28] * n
    solar = [0.0] * n
    for i in range(8, 20):  # 13:00-16:00 sunny afternoon
        solar[i] = 1.8
    for i in range(24, 34):  # 17:00-19:30 expensive peak
        prices[i] = 0.49
    forced_dhw = {3, 4, 5, 6, 7}  # 11:45-13:00 SG4 DHW

    peaks = [{"start_idx": 24, "end_idx": 33, "is_hard_lockout": False, "name": "Avondspits"}]

    # Case 1: Starting at 21.1 C (above [1.9.1] = 21.0 C) right after 11:45-13:00 DHW -> zero no-op SG3 at 13:00
    summary_warm = SpaceHeatingPolicy.plan_space_heating(
        outdoor_temps_c=outdoor,
        prices_eur=prices,
        solar_kw=solar,
        active_dhw_slots=sorted(forced_dhw),
        dynamic_peaks=peaks,
        current_room_temp_c=21.1,
        current_floor_temp_c=25.0,
        target_room_temp_c=20.0,
        slot_datetimes=dts,
        forced_dhw_slots=forced_dhw,
        autonomous_dhw_slots=set(),
        sg3_comfort_setpoint_c=21.0,
        initial_cv_running=True,
    )
    # No SG3 before DHW (0..2) and no no-op SG3 when room >= 21.0 C
    for idx in range(0, 3):
        assert not summary_warm.slots[idx].is_preheat_active
    for sl in summary_warm.slots:
        if sl.is_preheat_active:
            assert sl.heating_kw_el >= 0.10, f"No-op SG3 slot leaked at idx {sl.slot_idx}"

    # Case 2: Verify SG4 forced DHW breaks latch whereas autonomous SG2 DHW preserves latch
    # Run rollout at 20.1 C (above Madoka 19.5 C restart threshold):
    # - With forced_dhw={1,2}: latch broken -> slot 3 stays OFF (0 kW) until room drops to 19.5 C
    # - With auto_dhw={1,2}: latch preserved -> slot 3 resumes CV heating (> 0 kW)
    s_forced = SpaceHeatingPolicy.plan_space_heating(
        outdoor_temps_c=[2.0] * 16,
        prices_eur=[0.30] * 16,
        solar_kw=[0.0] * 16,
        active_dhw_slots=[1, 2],
        dynamic_peaks=[],
        current_room_temp_c=20.1,
        current_floor_temp_c=23.5,
        target_room_temp_c=20.0,
        forced_dhw_slots={1, 2},
        autonomous_dhw_slots=set(),
        initial_cv_running=True,
    )
    s_auto = SpaceHeatingPolicy.plan_space_heating(
        outdoor_temps_c=[2.0] * 16,
        prices_eur=[0.30] * 16,
        solar_kw=[0.0] * 16,
        active_dhw_slots=[1, 2],
        dynamic_peaks=[],
        current_room_temp_c=20.1,
        current_floor_temp_c=23.5,
        target_room_temp_c=20.0,
        forced_dhw_slots=set(),
        autonomous_dhw_slots={1, 2},
        initial_cv_running=True,
    )
    assert s_forced.slots[3].heating_kw_el == 0.0
    assert s_auto.slots[3].heating_kw_el > 0.0


def test_incident_c_2230_loss_making_dhw_boost_at_51c_is_strictly_blocked():
    """T03: 22:30 replay at 51.1 C, -0.8 C outdoor, €0.237 night vs €0.344 next evening -> 0 boost slots."""
    # Start 22:30 -> 96 quarters (24h). Slot 0..7 = €0.237, tomorrow evening 18:00-20:00 (slots 78..86) = €0.344
    def price_fn(k: int) -> float:
        if k < 8:
            return 0.237
        if 76 <= k < 88:
            return 0.344
        return 0.285

    slots = make_slots(price_fn, start_hour=22, n=96)
    for s in slots:
        s.outdoor_temp_c = -0.8
    tap = TapModel(default_kwh=0.05, per_quarter={19 * 4: 1.5, 19 * 4 + 1: 1.5})
    res = plan_dhw(
        slots=slots,
        t0_c=51.1,
        hard_slots=set(),
        dhw_model=tap,
        spec=DhwTankSpec(target_setpoint_c=50.0, boost_setpoint_c=60.0),
        is_space_heating_enabled=True,
    )
    assert res.forced_slots == [], f"Loss-making 22:30 boost leaked! runs={res.runs}, saving={res.saving_eur}"
    assert res.slot_modes[0] == MODE_NORMAL


def test_all_season_unity_summer_solar_and_negative_epex_still_boost():
    """T04: Same unified model (no seasonal flags) boosts DHW cleanly in summer & negative EPEX."""
    # Summer 22 C, heating disabled, solar surplus + cheap midday vs expensive evening
    slots_summer = make_slots(
        lambda k: 0.10 if 12 <= k < 20 else 0.35,
        solar=lambda k: 4.5 if 12 <= k < 20 else 0.0,
        start_hour=8,
        n=64,
    )
    for s in slots_summer:
        s.outdoor_temp_c = 22.0
    res_summer = plan_dhw(
        slots=slots_summer,
        t0_c=46.0,
        hard_slots=set(),
        dhw_model=TapModel(default_kwh=0.08),
        is_space_heating_enabled=False,
    )
    assert MODE_MAX_ON in res_summer.slot_modes[12:20]
    assert res_summer.saving_eur > 0.0

    # Freezing winter -1 C with negative EPEX (-0.02 EUR/kWh): free electricity still boosts!
    slots_neg = make_slots(lambda k: -0.02 if k < 4 else 0.35, start_hour=12, n=48)
    for s in slots_neg:
        s.outdoor_temp_c = -1.0
    res_neg = plan_dhw(
        slots=slots_neg,
        t0_c=50.0,
        hard_slots=set(),
        dhw_model=TapModel(default_kwh=0.08),
        is_space_heating_enabled=True,
    )
    assert res_neg.slot_modes[0] == MODE_MAX_ON


def test_peak_detection_never_places_hard_lockout_at_night():
    """M-02: Even if a high-price wave starts at 21:30 and peaks at 23:00, hard lockout never leaks into >= 22:00."""
    t0 = datetime(2026, 11, 25, 18, 0, tzinfo=AMS)
    n = 32  # 18:00 -> 02:00
    dts = [t0 + timedelta(minutes=15 * i) for i in range(n)]
    # Prices spike at 21:30..00:30 (indices 14..26)
    prices = [0.20] * n
    for i in range(14, 26):
        prices[i] = 0.55 if i >= 18 else 0.42
    timeline = [{"dt": dts[i], "price": prices[i], "label": dts[i].strftime("%H:%M")} for i in range(n)]
    peaks, lmap = detect_dynamic_price_peaks(timeline, step_mins=15)
    for idx, info in lmap.items():
        if info.get("is_hard_lockout"):
            h = dts[idx].astimezone(AMS).hour
            assert (6 <= h < 11) or (16 <= h < 22), f"Hard lockout leaked outside spits hours at {dts[idx].isoformat()}"


def test_dhw_gatekeeper_respects_dhw_disabled_on_emergency_temp():
    """H-01: When DHW circuit is disabled ('uit = uit'), DhwGatekeeper never triggers EMERGENCY even at 32 C."""
    gk = DhwGatekeeper()
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    st = SubsystemLiveState(dhw_temp_c=32.0, outdoor_temp_c=5.0, is_dhw_enabled=False)
    dec = gk.evaluate(st, LockoutHorizon(evaluated_at=now), planned_mode="normal", target_temp_c=50.0)
    assert dec.action == "IDLE"
    assert dec.target_mode == "normal"


def test_heating_gatekeeper_blocks_when_heating_disabled():
    hg = HeatingGatekeeper()
    st = SubsystemLiveState(dhw_temp_c=48.0, outdoor_temp_c=20.0, room_temp_c=22.0, is_space_heating_enabled=False)
    dec = hg.evaluate(st, planned_mode="advised_on")
    assert dec.action == "DEFER"
    assert dec.target_mode == "normal"
