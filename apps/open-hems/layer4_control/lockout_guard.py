"""
Layer 4: Live Peak Lockout Comfort & DHW-Completion Guard
=========================================================
Pure Layer 4 runtime safety net executed on every dispatch tick before
DHW supervision and Smart Grid actuation:

  1. DHW Finish-First Guard (Rule 2):
     If a hard peak lockout (forced_off / SG1) is requested while a DHW run
     is physically in progress (3-way valve on DHW & compressor heating) or
     the boiler tank is below the comfort minimum (42.0 °C), defer SG1 so
     the DHW run completes cleanly to setpoint/comfort.
  2. Live CV Comfort Guard (Rule 1):
     Once DHW is not blocking, verify room comfort before engaging/holding SG1:
       - New lockout start: require room_temp >= setpoint - 0.2 °C.
       - Active lockout floor: release SG1 if room_temp < setpoint - 0.5 °C.
     If CV comfort is OK after DHW completes, allow forced_off to engage for
     the remainder of the peak window.

Zero Home Assistant I/O; fully deterministic and unit-testable.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional

from layer3_scheduling.lockout_economics import (
    CV_LOCKOUT_MIN_COMFORT_MARGIN_C,
    CV_LOCKOUT_START_MARGIN_C,
    DHW_LOCKOUT_COMFORT_MIN_C,
    resolve_cv_lockout_floors,
)


@dataclass(frozen=True)
class LiveLockoutGuardResult:
    effective_requested_mode: str
    deferred: bool
    guard_type: Optional[str]  # None | "dhw_finish_first" | "dhw_comfort_floor" | "cv_comfort_start" | "cv_comfort_min"
    reason: Optional[str] = None
    trigger_replan: bool = False


def evaluate_live_lockout_guard(
    requested_mode: str,
    *,
    is_dhw_enabled: bool = True,
    dhw_heating_observed: bool = False,
    in_flight_dhw_run: Optional[Dict[str, Any]] = None,
    tank_temp_c: Optional[float] = None,
    dhw_setpoint_c: float = 50.0,
    room_temp_c: Optional[float] = None,
    room_setpoint_c: Optional[float] = None,
    eco_room_temp_c: Optional[float] = None,
    use_eco_floor: bool = True,
    currently_in_sg1: bool = False,
    prev_dhw_heating_observed: bool = False,
    dhw_hysteresis_c: float = 0.2,
    dhw_comfort_min_c: float = DHW_LOCKOUT_COMFORT_MIN_C,
    cv_start_margin_c: float = CV_LOCKOUT_START_MARGIN_C,
    cv_min_margin_c: float = CV_LOCKOUT_MIN_COMFORT_MARGIN_C,
) -> LiveLockoutGuardResult:
    """
    Evaluates live DHW-completion and CV-comfort guards on each dispatch tick.

    When `prev_dhw_heating_observed` transitions True -> False during a peak
    (`advised_off` / `forced_off`), `trigger_replan=True` signals the daemon to
    refresh Layer 3 immediately so CV comfort is checked and `forced_off` can
    engage for the remainder of the peak if comfort permits.
    """
    mode = str(requested_mode or "normal").strip().lower()
    dhw_just_finished = bool(prev_dhw_heating_observed and not dhw_heating_observed)

    if mode != "forced_off":
        # If a DHW run just completed during an advised_off peak window (e.g. trimmed by Layer 3),
        # trigger a fresh plan so Layer 3 re-checks CV comfort and engages forced_off if OK.
        return LiveLockoutGuardResult(
            effective_requested_mode=mode,
            deferred=False,
            guard_type=None,
            reason=None,
            trigger_replan=(dhw_just_finished and mode == "advised_off"),
        )

    # 1. DHW Finish-First & Comfort Floor Guard
    if is_dhw_enabled:
        in_flight_target = (
            float(in_flight_dhw_run.get("target_temp_c", dhw_setpoint_c))
            if in_flight_dhw_run
            else None
        )
        completion_target = max(
            float(dhw_comfort_min_c),
            in_flight_target if in_flight_target is not None else float(dhw_setpoint_c),
        )
        dhw_below_target = (tank_temp_c is None) or (float(tank_temp_c) < completion_target - dhw_hysteresis_c)

        if dhw_heating_observed and dhw_below_target:
            keep_mode = str(in_flight_dhw_run.get("mode", "forced_on")) if in_flight_dhw_run else "normal"
            t_str = f"{float(tank_temp_c):.1f}°C" if tank_temp_c is not None else "onbekend"
            return LiveLockoutGuardResult(
                effective_requested_mode=keep_mode,
                deferred=True,
                guard_type="dhw_finish_first",
                reason=(
                    f"Spitsblok uitgesteld: actieve DHW-run eerst afmaken tot {completion_target:.1f}°C "
                    f"(huidig {t_str}); daarna controle op CV-comfort voor resterende spits."
                ),
                trigger_replan=False,
            )

        if tank_temp_c is not None and float(tank_temp_c) < float(dhw_comfort_min_c) - 1e-6:
            return LiveLockoutGuardResult(
                effective_requested_mode="normal",
                deferred=True,
                guard_type="dhw_comfort_floor",
                reason=(
                    f"Spitsblok uitgesteld: boilervat ({float(tank_temp_c):.1f}°C) onder comfortgrens "
                    f"({float(dhw_comfort_min_c):.1f}°C)."
                ),
                trigger_replan=False,
            )

    # 2. Live CV Comfort Gate (checked once DHW is finished / not blocking)
    if room_temp_c is not None and room_setpoint_c is not None:
        r_t = float(room_temp_c)
        sp = float(room_setpoint_c)
        start_floor, min_floor, floor_src = resolve_cv_lockout_floors(
            target_room_c=sp,
            eco_room_temp_c=eco_room_temp_c,
            use_eco_floor=use_eco_floor,
            start_margin_c=float(cv_start_margin_c),
            min_margin_c=float(cv_min_margin_c),
        )
        floor_tag = f"Eco-grens {min_floor:.1f}°C" if floor_src == "hp_eco_preset" else f"comfortminimum {min_floor:.1f}°C"

        if r_t < min_floor - 1e-6:
            return LiveLockoutGuardResult(
                effective_requested_mode="normal",
                deferred=True,
                guard_type="cv_comfort_min",
                reason=(
                    f"Spitsblok vrijgegeven: woonkamer ({r_t:.1f}°C) onder {floor_tag} "
                    f"(setpoint {sp:.1f}°C)."
                ),
                trigger_replan=True,
            )

        if (not currently_in_sg1) and r_t < start_floor - 1e-6:
            return LiveLockoutGuardResult(
                effective_requested_mode="normal",
                deferred=True,
                guard_type="cv_comfort_start",
                reason=(
                    f"Spitsblok geweigerd: woonkamer ({r_t:.1f}°C) reeds onder startgrens "
                    f"({start_floor:.1f}°C, {floor_tag}, setpoint {sp:.1f}°C)."
                ),
                trigger_replan=True,
            )

    # All comfort & DHW checks passed -> engage/keep forced_off
    return LiveLockoutGuardResult(
        effective_requested_mode="forced_off",
        deferred=False,
        guard_type=None,
        reason=None,
        trigger_replan=dhw_just_finished,
    )
