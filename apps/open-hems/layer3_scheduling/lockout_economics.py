"""
Layer 3: Dynamic Peak Lockout Cost-Benefit Engine (A/B Counterfactual)
======================================================================
Replaces fixed-wattage peak heuristics with an energy-conserving A/B cost
comparison for every candidate hard spitsblok (forced_off / SG1):

  Scenario B (Run-through / advised_off -> SG2):
    Heat pump continues running through [h0 .. h1], delivering Q_peak_th at
    peak tariffs (incl. solar surplus valuation), peak COP(T_out), and
    empirical peak defrost overhead from the self-learned TempPowerModel.

  Scenario A (Block + Post-Peak Recovery):
    Compressor forced OFF during [h0 .. h1] (0 kWh_el, 0 peak defrosts).
    The house cools slightly according to the 2R1C model, saving a small
    envelope loss Q_loss_saved. After h1, the remaining shifted heat
    (Q_needed = Q_peak_th - Q_loss_saved) is delivered across the recovery
    horizon [h1+1 .. eval_end] weighted by the physical rebound profile,
    paying:
      1. Post-peak electricity tariffs (with solar surplus valuation),
      2. Post-peak COP(T_out),
      3. Post-peak empirical defrost overhead at post-peak temperatures,
      4. Cold-start transient inefficiency (startup surge above steady power
         from the learned TempPowerModel at the restart temperature).

Conservation of energy is guaranteed identically: both scenarios deliver the
exact same net thermal comfort state, and the percentage saving is measured
against the peak-window baseline cost at stake (invariant to recovery window length).

Decision rule:
  Activate forced_off (SG1) only when net relative saving exceeds
  `min_saving_pct` (default 10.0%, configurable via `peak_lockout.min_saving_pct`).
  Otherwise downgrade the candidate crest to `advised_off` (let the unit modulate).

Pure Layer 3 module: zero Home Assistant entity IDs, zero I/O.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import math

from layer2_calibration.temp_power_model import TempPowerModel
from layer3_scheduling.dhw_financials import calculate_slot_financials
from layer3_scheduling.space_heating_policy import SpaceHeatingPolicy
from models.physics import (
    STARTUP_SURGE_LOSS_FRACTION,
    HYDRONIC_LOOP_REHEAT_KWH_TH,
    COLD_START_DEFROST_MIN_KWH,
    cv_cold_start_defrost_kwh,
    cv_cold_start_waste_kwh,
)


# ---------------------------------------------------------------------------
# Simple, easily-adjustable threshold configuration
# ---------------------------------------------------------------------------
DEFAULT_MIN_LOCKOUT_SAVING_PCT: float = 10.0   # Stop (forced_off) only when net saving > 10%
DEFAULT_STANDARD_MAX_LOCKOUT_MINS: float = 150.0  # Standard 2.5h winter cap when tight (-0.5°C) comfort margin applies
DEFAULT_MAX_LOCKOUT_MINS: float = 300.0        # Dynamic comfort-driven ceiling with HP Eco floor (5h safety cap)
DEFAULT_USE_HP_ECO_FLOOR: bool = True          # Use heat pump Eco preset temp (clamped safely) as lockout floor
IN_FLIGHT_HYSTERESIS_PCT: float = 2.0          # Anti-chatter hysteresis once already in forced_off
RECOVERY_WINDOW_HOURS: float = 4.0             # Post-peak recovery window (~floor R*C time constant)
REBOUND_TAU_HOURS: float = 1.0                 # Sharper post-peak rebound weighting (heaviest in first 1.0-1.5h)
MIN_ACTIVE_CV_KWH_FOR_AB: float = 0.08         # Below this peak CV kWh, fallback to pure price spread (DHW guard)
COLD_START_DEFROST_TEMP_C: float = 2.0         # Legacy reference constant (smooth ramp 4.0 -> 1.0 °C in Layer 0)
CV_LOCKOUT_START_MARGIN_C: float = 0.2         # Room must be >= target - 0.2°C before starting a new hard lockout (without Eco)
CV_LOCKOUT_MIN_COMFORT_MARGIN_C: float = 0.5   # Projected room temp during lockout must stay >= target - 0.5°C (without Eco)
CV_LOCKOUT_MAX_ECO_DROP_C: float = 2.5         # Safety bound: Eco floor never drops more than 2.5°C below target setpoint
CV_LOCKOUT_ECO_START_HEADROOM_C: float = 0.3   # Minimum thermal headroom above Eco floor required before starting SG1
DHW_LOCKOUT_COMFORT_MIN_C: float = 42.0        # Minimum DHW tank temp before allowing hard lockout
RECOVERY_HEADROOM_MAX_LOAD_RATIO: float = 0.85 # Block lockout if post-peak baseline heat loss >= 85% of net HP capacity

# key: (default, lower_bound, upper_bound) for numeric settings
PEAK_LOCKOUT_SETTINGS_SPEC: Dict[str, Tuple[float, float, float]] = {
    "min_saving_pct": (DEFAULT_MIN_LOCKOUT_SAVING_PCT, 0.0, 50.0),
    "max_lockout_mins": (DEFAULT_MAX_LOCKOUT_MINS, 60.0, 360.0),
}
PEAK_LOCKOUT_BOOL_DEFAULTS: Dict[str, bool] = {
    "use_hp_eco_floor": DEFAULT_USE_HP_ECO_FLOOR,
}


def resolve_cv_lockout_floors(
    target_room_c: float,
    eco_room_temp_c: Optional[float] = None,
    use_eco_floor: bool = DEFAULT_USE_HP_ECO_FLOOR,
    start_margin_c: float = CV_LOCKOUT_START_MARGIN_C,
    min_margin_c: float = CV_LOCKOUT_MIN_COMFORT_MARGIN_C,
) -> Tuple[float, float, str]:
    """
    Single Source of Truth for Layer 3 & Layer 4 CV lockout room-temperature floors.
    Returns `(start_floor_c, min_floor_c, source)`:
      - When `use_eco_floor` is enabled and a valid heat-pump Eco preset temperature
        is provided, uses `eco_room_temp_c` clamped safely to
        `[target - 2.5°C, target - min_margin_c]` as the minimum floor and requires
        at least `0.3°C` headroom above it to start a new lockout.
      - Otherwise falls back to `(target - start_margin_c, target - min_margin_c)`.
    """
    sp = float(target_room_c)
    default_start = round(sp - float(start_margin_c), 2)
    default_min = round(sp - float(min_margin_c), 2)

    if use_eco_floor and eco_room_temp_c is not None:
        try:
            eco_val = float(eco_room_temp_c)
        except (TypeError, ValueError):
            eco_val = float("nan")
        if not math.isnan(eco_val) and not math.isinf(eco_val) and eco_val < default_min - 1e-6:
            safe_lo = round(sp - CV_LOCKOUT_MAX_ECO_DROP_C, 2)
            min_floor = round(max(safe_lo, min(default_min, eco_val)), 2)
            start_floor = round(min(default_start, min_floor + CV_LOCKOUT_ECO_START_HEADROOM_C), 2)
            return start_floor, min_floor, "hp_eco_preset"

    return default_start, default_min, "setpoint_margin"


def effective_peak_lockout_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Reads cfg['peak_lockout'] with defaults and safe clamping."""
    raw = (cfg or {}).get("peak_lockout", {}) or {}
    out: Dict[str, Any] = {}
    for key, (default, lo, hi) in PEAK_LOCKOUT_SETTINGS_SPEC.items():
        val = raw.get(key, default)
        try:
            fval = float(val)
            if math.isnan(fval) or math.isinf(fval):
                fval = default
        except (TypeError, ValueError):
            fval = default
        out[key] = round(max(lo, min(hi, fval)), 2)
    for bkey, bdef in PEAK_LOCKOUT_BOOL_DEFAULTS.items():
        bval = raw.get(bkey, bdef)
        out[bkey] = bool(bval) if isinstance(bval, bool) else bdef
    return out


def validate_peak_lockout_settings(update: Any) -> Dict[str, Any]:
    """Strict validator for POST /api/settings {'peak_lockout': {...}}."""
    if not isinstance(update, dict):
        raise ValueError("peak_lockout must be an object")
    clean: Dict[str, Any] = {}
    for key, raw_val in update.items():
        if key in PEAK_LOCKOUT_BOOL_DEFAULTS:
            if not isinstance(raw_val, bool):
                raise ValueError(f"{key} must be a boolean")
            clean[key] = raw_val
            continue
        if key not in PEAK_LOCKOUT_SETTINGS_SPEC:
            raise ValueError(f"Unknown peak_lockout setting: {key}")
        _, lo, hi = PEAK_LOCKOUT_SETTINGS_SPEC[key]
        if raw_val is None or isinstance(raw_val, bool):
            raise ValueError(f"{key} must be a number between {lo} and {hi}")
        try:
            fval = float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a number between {lo} and {hi}") from exc
        if math.isnan(fval) or math.isinf(fval) or not (lo <= fval <= hi):
            raise ValueError(f"{key} must be between {lo} and {hi}")
        clean[key] = round(fval, 2)
    return clean


@dataclass(frozen=True)
class LockoutEconomicsResult:
    """Transparent financial & physical breakdown for a single candidate spitsblok."""
    should_lockout: bool
    saving_pct: float
    saving_eur: float
    peak_block_cost_run_through_eur: float
    total_cost_block_eur: float
    total_cost_run_through_eur: float
    startup_penalty_eur: float
    cv_kwh_peak_run_through: float
    cv_kwh_recovery_block: float
    q_peak_th_kwh: float
    q_loss_saved_th_kwh: float
    defrost_kwh_peak_avoided: float
    defrost_kwh_post_incurred: float
    startup_surge_kwh: float
    avg_peak_temp_c: float
    avg_post_temp_c: float
    avg_peak_cop: float
    avg_post_cop: float
    min_saving_pct: float
    effective_threshold_pct: float
    basis: str  # "cv_ab_simulation" | "price_spread_idle_cv"
    reason: str
    blocked_by: Optional[str] = None  # None | "cv_comfort_start" | "cv_comfort_min" | "insufficient_recovery_headroom" | "below_saving_threshold"
    room_temp_at_start_c: Optional[float] = None
    min_room_temp_lockout_c: Optional[float] = None
    recovery_load_ratio: Optional[float] = None
    cold_start_defrost_kwh: float = 0.0
    min_comfort_floor_c: Optional[float] = None
    start_comfort_floor_c: Optional[float] = None
    comfort_floor_source: str = "setpoint_margin"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "should_lockout": self.should_lockout,
            "saving_pct": round(self.saving_pct, 2),
            "saving_eur": round(self.saving_eur, 4),
            "peak_block_cost_run_through_eur": round(self.peak_block_cost_run_through_eur, 4),
            "total_cost_block_eur": round(self.total_cost_block_eur, 4),
            "total_cost_run_through_eur": round(self.total_cost_run_through_eur, 4),
            "startup_penalty_eur": round(self.startup_penalty_eur, 4),
            "cv_kwh_peak_run_through": round(self.cv_kwh_peak_run_through, 3),
            "cv_kwh_recovery_block": round(self.cv_kwh_recovery_block, 3),
            "q_peak_th_kwh": round(self.q_peak_th_kwh, 3),
            "q_loss_saved_th_kwh": round(self.q_loss_saved_th_kwh, 3),
            "defrost_kwh_peak_avoided": round(self.defrost_kwh_peak_avoided, 3),
            "defrost_kwh_post_incurred": round(self.defrost_kwh_post_incurred, 3),
            "startup_surge_kwh": round(self.startup_surge_kwh, 3),
            "cold_start_defrost_kwh": round(self.cold_start_defrost_kwh, 3),
            "avg_peak_temp_c": round(self.avg_peak_temp_c, 2),
            "avg_post_temp_c": round(self.avg_post_temp_c, 2),
            "avg_peak_cop": round(self.avg_peak_cop, 2),
            "avg_post_cop": round(self.avg_post_cop, 2),
            "min_saving_pct": round(self.min_saving_pct, 2),
            "effective_threshold_pct": round(self.effective_threshold_pct, 2),
            "basis": self.basis,
            "blocked_by": self.blocked_by,
            "room_temp_at_start_c": round(self.room_temp_at_start_c, 2) if self.room_temp_at_start_c is not None else None,
            "min_room_temp_lockout_c": round(self.min_room_temp_lockout_c, 2) if self.min_room_temp_lockout_c is not None else None,
            "min_comfort_floor_c": round(self.min_comfort_floor_c, 2) if self.min_comfort_floor_c is not None else None,
            "start_comfort_floor_c": round(self.start_comfort_floor_c, 2) if self.start_comfort_floor_c is not None else None,
            "comfort_floor_source": self.comfort_floor_source,
            "recovery_load_ratio": round(self.recovery_load_ratio, 3) if self.recovery_load_ratio is not None else None,
            "reason": self.reason,
        }


def _slot_electricity_cost(
    el_kw: float,
    price_all_in: float,
    solar_kw: float,
    unalloc_kw: float,
    step_hours: float,
    tariff_provider: Optional[Any],
) -> Tuple[float, float]:
    """Returns (cost_eur, effective_price_eur_per_kwh) for adding el_kw in a slot."""
    if el_kw <= 1e-6:
        return 0.0, float(price_all_in)
    cost_eur, _, _, eff_p = calculate_slot_financials(
        solar_kw=max(0.0, float(solar_kw)),
        unalloc_kw=max(0.0, float(unalloc_kw)),
        el_demand_kw=max(0.0, float(el_kw)),
        price_all_in=float(price_all_in),
        step_hours=step_hours,
        tariff_provider=tariff_provider,
    )
    return float(cost_eur), float(eff_p)


def _estimate_cold_start_surge_kwh(
    t_restart_c: float,
    step_hours: float,
    temp_power_model: TempPowerModel,
    params: Dict[str, Any],
) -> float:
    """
    Computes the extra electrical energy (kWh_el) drawn above steady-state power
    during the exponential startup ramp (slots 2..5) at `t_restart_c`.
    """
    emp = temp_power_model.predict(t_restart_c, fallback_params=params)
    decay_slots = max(0.5, float(params.get("surge_decay_slots", SpaceHeatingPolicy.SURGE_DECAY_SLOTS)))
    delta_kw = max(0.0, emp.surge_kw - emp.steady_kw)
    if delta_kw <= 1e-6:
        return 0.0
    # Slot 2 = full delta_kw, slots 3..6 decay exponentially with tau = decay_slots
    extra_kw_slots = delta_kw + sum(delta_kw * math.exp(-k / decay_slots) for k in range(1, 5))
    return extra_kw_slots * step_hours


def evaluate_peak_lockout_economics(
    hard_start_idx: int,
    hard_end_idx: int,
    outdoor_temps_c: Sequence[float],
    prices_eur: Sequence[float],
    solar_kw: Sequence[float],
    unallocated_kw: Sequence[float],
    wind_speeds_ms: Optional[Sequence[float]] = None,
    solar_radiation_w_m2: Optional[Sequence[float]] = None,
    current_room_temp_c: Optional[float] = None,
    current_floor_temp_c: Optional[float] = None,
    target_room_temp_c: Optional[float] = None,
    eco_room_temp_c: Optional[float] = None,
    use_eco_floor: bool = DEFAULT_USE_HP_ECO_FLOOR,
    is_heating_enabled: bool = True,
    step_hours: float = 0.25,
    temp_power_model: Optional[TempPowerModel] = None,
    tariff_provider: Optional[Any] = None,
    act_params: Optional[Dict[str, Any]] = None,
    min_saving_pct: float = DEFAULT_MIN_LOCKOUT_SAVING_PCT,
    is_in_flight_continuation: bool = False,
    dhw_slots: Optional[Set[int]] = None,
    _precomputed: Optional[Dict[str, Any]] = None,
) -> LockoutEconomicsResult:
    """
    Evaluates whether stopping the heat pump (forced_off / SG1) for [hard_start_idx .. hard_end_idx]
    saves more than `min_saving_pct` (%) compared to running through (advised_off / SG2).
    """
    n_slots = len(outdoor_temps_c)
    h0 = max(0, int(hard_start_idx))
    h1 = min(n_slots - 1, int(hard_end_idx))
    eff_thresh = (
        max(0.0, float(min_saving_pct) - IN_FLIGHT_HYSTERESIS_PCT)
        if is_in_flight_continuation
        else float(min_saving_pct)
    )

    if n_slots == 0 or h0 > h1:
        return LockoutEconomicsResult(
            should_lockout=False, saving_pct=0.0, saving_eur=0.0,
            peak_block_cost_run_through_eur=0.0, total_cost_block_eur=0.0,
            total_cost_run_through_eur=0.0, startup_penalty_eur=0.0,
            cv_kwh_peak_run_through=0.0, cv_kwh_recovery_block=0.0,
            q_peak_th_kwh=0.0, q_loss_saved_th_kwh=0.0,
            defrost_kwh_peak_avoided=0.0, defrost_kwh_post_incurred=0.0, startup_surge_kwh=0.0,
            avg_peak_temp_c=10.0, avg_post_temp_c=10.0, avg_peak_cop=3.5, avg_post_cop=3.5,
            min_saving_pct=min_saving_pct, effective_threshold_pct=eff_thresh,
            basis="price_spread_idle_cv", reason="Ongeldig spitsvenster",
        )

    params = act_params if act_params is not None else SpaceHeatingPolicy.get_active_parameters()
    tp_model = temp_power_model or TempPowerModel.from_dict(params.get("cv_temp_power_model"))

    recovery_slots = max(4, int(round(RECOVERY_WINDOW_HOURS / step_hours)))
    eval_end = min(n_slots, h1 + 1 + recovery_slots)
    post_indices = list(range(h1 + 1, eval_end))
    if not post_indices:
        post_indices = [k for k in range(max(0, h0 - recovery_slots), h0)] or [h1]

    peak_temps = [float(outdoor_temps_c[k]) for k in range(h0, h1 + 1)]
    post_temps = [float(outdoor_temps_c[k]) for k in post_indices]
    avg_peak_temp = sum(peak_temps) / len(peak_temps)
    avg_post_temp = sum(post_temps) / len(post_temps)
    avg_peak_cop = sum(SpaceHeatingPolicy.calculate_cop(t) for t in peak_temps) / len(peak_temps)
    avg_post_cop = sum(SpaceHeatingPolicy.calculate_cop(t) for t in post_temps) / len(post_temps)

    mean_outdoor = sum(float(t) for t in outdoor_temps_c) / n_slots
    is_heating_season = (mean_outdoor < SpaceHeatingPolicy.SUMMER_LOCKOUT_OUTDOOR_C) and bool(is_heating_enabled)

    # Pre-compute building gains and UA per slot (reuse when called in window optimizer)
    if _precomputed is not None:
        ua_slots = _precomputed["ua_slots"]
        gains_kw = _precomputed["gains_kw"]
    else:
        ua_slots = []
        gains_kw = []
        for i in range(n_slots):
            v_wind = float(wind_speeds_ms[i]) if (wind_speeds_ms and i < len(wind_speeds_ms)) else 0.0
            ua_slots.append(params["ua_kw_per_k"] + params["c_wind_kw_per_k_ms"] * max(0.0, v_wind - 2.0))
            if solar_radiation_w_m2 is not None and i < len(solar_radiation_w_m2):
                ghi_kw_m2 = max(0.0, float(solar_radiation_w_m2[i])) / 1000.0
            else:
                ghi_kw_m2 = max(0.0, float(solar_kw[i])) / SpaceHeatingPolicy.PV_KW_PER_KW_M2_GHI
            gains_kw.append(SpaceHeatingPolicy.INTERNAL_GAINS_KW + SpaceHeatingPolicy.SOLAR_APERTURE_M2 * ghi_kw_m2)

    target_room = round(float(target_room_temp_c), 1) if target_room_temp_c is not None else SpaceHeatingPolicy.TARGET_ROOM_TEMP_C
    t_r0 = float(current_room_temp_c) if current_room_temp_c is not None else target_room
    t_f0 = float(current_floor_temp_c) if current_floor_temp_c is not None else (t_r0 + (1.5 if is_heating_season else -0.2))
    dhw_set = set(dhw_slots or set())
    emitter_kw_per_k = float(params.get("emitter_kw_per_k", SpaceHeatingPolicy.DAIKIN_EMITTER_KW_PER_K))
    base_max_heat_kw = float(params.get("max_heat_kw", SpaceHeatingPolicy.DAIKIN_MAX_HEAT_KW))

    def _slot_heat_limits(t_out_c: float) -> Tuple[float, float]:
        emp_s = tp_model.predict(t_out_c, fallback_params=params)
        cop_s = SpaceHeatingPolicy.calculate_cop(t_out_c)
        return (emitter_kw_per_k, max(base_max_heat_kw, emp_s.surge_kw * cop_s))

    if is_heating_season:
        # 1. Roll forward identically from slot 0 to h0 (using temp-aware HP thermal capacity)
        if _precomputed is not None and "roll_tr" in _precomputed and h0 < len(_precomputed["roll_tr"]):
            t_r_h0 = _precomputed["roll_tr"][h0]
            t_f_h0 = _precomputed["roll_tf"][h0]
        else:
            t_r_h0, t_f_h0 = t_r0, t_f0
            for idx in range(0, h0):
                t_out_i = float(outdoor_temps_c[idx])
                t_r_h0, t_f_h0, _ = SpaceHeatingPolicy._simulate_slot(
                    t_r_h0, t_f_h0, (idx not in dhw_set), target_room,
                    gains_kw[idx], t_out_i, ua_slots[idx], step_hours, _slot_heat_limits(t_out_i),
                )

        # 2. Simulate peak window [h0..h1] for BOTH branches to obtain:
        #    - Exact thermal energy Q_peak_th delivered by Scenario B (run-through)
        #    - Exact electrical + empirical defrost cost of Scenario B during [h0..h1]
        #    - Exact passive envelope heat loss saved in Scenario A while room cools slightly
        #    - Projected minimum room temperature during Scenario A (for hard CV comfort gate)
        t_rb, t_fb = t_r_h0, t_f_h0
        t_ra, t_fa = t_r_h0, t_f_h0
        room_temp_at_start = t_r_h0
        min_room_temp_lockout = t_r_h0
        thermo_off_kw = float(params.get("thermo_off_cutoff_w", SpaceHeatingPolicy.THERMO_OFF_CUTOFF_W)) / 1000.0
        thermo_off_margin = float(params.get("thermo_off_room_margin_c", SpaceHeatingPolicy.THERMO_OFF_ROOM_MARGIN_C))

        q_peak_th_kwh = 0.0
        q_loss_saved_th_kwh = 0.0
        cost_b_peak_eur = 0.0
        cv_kwh_peak_b = 0.0
        defrost_kwh_peak_b = 0.0

        for idx in range(h0, h1 + 1):
            t_out = float(outdoor_temps_c[idx])
            cop = SpaceHeatingPolicy.calculate_cop(t_out)
            emp = tp_model.predict(t_out, fallback_params=params)

            # Scenario B: Daikin runs through
            allow_b = idx not in dhw_set
            t_rb_next, t_fb_next, q_drive_b = SpaceHeatingPolicy._simulate_slot(
                t_rb, t_fb, allow_b, target_room,
                gains_kw[idx], t_out, ua_slots[idx], step_hours, _slot_heat_limits(t_out),
            )
            # Scenario A: Forced OFF (0 heat)
            t_ra_next, t_fa_next = SpaceHeatingPolicy._advance_thermal_state(
                t_ra, t_fa, 0.0, gains_kw[idx], t_out, ua_slots[idx], step_hours
            )
            if t_ra_next < min_room_temp_lockout:
                min_room_temp_lockout = t_ra_next

            # Exact envelope heat loss saved while Scenario A's room sits slightly cooler
            mean_tr_b = 0.5 * (t_rb + t_rb_next)
            mean_tr_a = 0.5 * (t_ra + t_ra_next)
            q_loss_saved_th_kwh += ua_slots[idx] * max(0.0, mean_tr_b - mean_tr_a) * step_hours

            p_raw = q_drive_b / max(1.0, cop) if (allow_b and q_drive_b > 0.0) else 0.0
            if allow_b and p_raw > 0.0 and not (p_raw < thermo_off_kw and t_rb >= target_room - thermo_off_margin):
                # Use the learned TempPowerModel envelope for electrical draw;
                # keep exact electric-to-thermal identity (q_th_actual = p_el_steady * COP)
                p_el_steady = max(emp.floor_kw, min(emp.surge_kw, max(p_raw, emp.steady_kw if t_out <= 4.0 else p_raw)))
                q_th_slot = p_el_steady * cop * step_hours
                df_kwh_slot = emp.defrost_events_per_hour * step_hours * emp.defrost_extra_kwh
                slot_el_kwh = p_el_steady * step_hours + df_kwh_slot

                slot_cost, _ = _slot_electricity_cost(
                    el_kw=slot_el_kwh / step_hours,
                    price_all_in=float(prices_eur[idx]),
                    solar_kw=float(solar_kw[idx]),
                    unalloc_kw=float(unallocated_kw[idx]),
                    step_hours=step_hours,
                    tariff_provider=tariff_provider,
                )
                q_peak_th_kwh += q_th_slot
                cv_kwh_peak_b += slot_el_kwh
                defrost_kwh_peak_b += df_kwh_slot
                cost_b_peak_eur += slot_cost

            t_rb, t_fb = t_rb_next, t_fb_next
            t_ra, t_fa = t_ra_next, t_fa_next

        # If CV actually consumes meaningful energy during the peak window, run full energy-conserving A/B
        if cv_kwh_peak_b >= MIN_ACTIVE_CV_KWH_FOR_AB and cost_b_peak_eur > 1e-4 and q_peak_th_kwh > 1e-3:
            # 3. Net shifted thermal energy that Scenario A must recover after h1
            q_needed_th_kwh = max(0.0, q_peak_th_kwh - q_loss_saved_th_kwh)

            # Distribute recovery heat across post_indices using sharper exponential rebound weighting
            # (heaviest in the first ~1.0-1.5h immediately after restart)
            tau_rec_slots = max(2.0, REBOUND_TAU_HOURS / step_hours)
            raw_weights = [math.exp(-m / tau_rec_slots) for m in range(len(post_indices))]
            w_sum = sum(raw_weights) or 1.0
            weights = [w / w_sum for w in raw_weights]

            cost_a_recovery_eur = 0.0
            cv_kwh_recovery_a = 0.0
            defrost_kwh_post_a = 0.0
            post_loss_kw_sum = 0.0
            post_net_cap_kw_sum = 0.0

            for k_idx, w_k in zip(post_indices, weights):
                q_k = q_needed_th_kwh * w_k
                t_k = float(outdoor_temps_c[k_idx])
                cop_k = SpaceHeatingPolicy.calculate_cop(t_k)
                emp_k = tp_model.predict(t_k, fallback_params=params)

                # Track post-peak baseline heat loss vs net HP capacity (for recovery headroom gate)
                loss_k = max(0.0, ua_slots[k_idx] * max(0.0, target_room - t_k) - gains_kw[k_idx])
                gross_cap_k = max(base_max_heat_kw, emp_k.surge_kw * cop_k)
                defrost_duty_k = max(0.70, 1.0 - emp_k.defrost_events_per_hour * 0.15)
                post_loss_kw_sum += loss_k
                post_net_cap_kw_sum += gross_cap_k * defrost_duty_k

                el_steady_kwh = q_k / max(1.0, cop_k)
                # Defrost overhead scales proportionally with active compressor runtime needed for recovery
                runtime_hours_equiv = el_steady_kwh / max(0.5, emp_k.steady_kw)
                df_kwh_k = emp_k.defrost_events_per_hour * runtime_hours_equiv * emp_k.defrost_extra_kwh
                total_el_k = el_steady_kwh + df_kwh_k

                # Exact marginal cost of adding recovery load ON TOP of baseline CV heating:
                # cost(base + rec) - cost(base) so PV already consumed by baseline CV isn't double-counted.
                base_el_kw = emp_k.steady_kw
                rec_kw = total_el_k / step_hours
                cost_base_k, _ = _slot_electricity_cost(
                    el_kw=base_el_kw,
                    price_all_in=float(prices_eur[k_idx]),
                    solar_kw=float(solar_kw[k_idx]),
                    unalloc_kw=float(unallocated_kw[k_idx]),
                    step_hours=step_hours,
                    tariff_provider=tariff_provider,
                )
                cost_tot_k, _ = _slot_electricity_cost(
                    el_kw=base_el_kw + rec_kw,
                    price_all_in=float(prices_eur[k_idx]),
                    solar_kw=float(solar_kw[k_idx]),
                    unalloc_kw=float(unallocated_kw[k_idx]),
                    step_hours=step_hours,
                    tariff_provider=tariff_provider,
                )
                cost_a_recovery_eur += max(0.0, cost_tot_k - cost_base_k)
                cv_kwh_recovery_a += total_el_k
                defrost_kwh_post_a += df_kwh_k

            avg_post_loss_kw = post_loss_kw_sum / len(post_indices)
            avg_post_net_cap_kw = max(1.0, post_net_cap_kw_sum / len(post_indices))
            recovery_load_ratio = avg_post_loss_kw / avg_post_net_cap_kw

            # 4. Cold-start transient penalty (shared Layer 0 SOT: surge COP loss + hydronic loop reheat
            #    + smooth 4.0 -> 1.0 °C cold-start defrost ramp) at the restart slot (h1 + 1)
            restart_idx = post_indices[0]
            t_restart = float(outdoor_temps_c[restart_idx])
            cop_restart = SpaceHeatingPolicy.calculate_cop(t_restart)
            emp_restart = tp_model.predict(t_restart, fallback_params=params)
            startup_surge_kwh = _estimate_cold_start_surge_kwh(t_restart, step_hours, tp_model, params)
            cold_start_defrost_kwh = cv_cold_start_defrost_kwh(t_restart, emp_restart.defrost_extra_kwh)
            startup_waste_kwh = cv_cold_start_waste_kwh(
                t_out_c=t_restart,
                startup_surge_extra_kwh=startup_surge_kwh,
                cop_cv=cop_restart,
                defrost_extra_kwh=emp_restart.defrost_extra_kwh,
            )
            _, eff_p_restart = _slot_electricity_cost(
                el_kw=emp_restart.surge_kw,
                price_all_in=float(prices_eur[restart_idx]),
                solar_kw=float(solar_kw[restart_idx]),
                unalloc_kw=float(unallocated_kw[restart_idx]),
                step_hours=step_hours,
                tariff_provider=tariff_provider,
            )
            startup_penalty_eur = startup_waste_kwh * eff_p_restart

            total_cost_a = cost_a_recovery_eur + startup_penalty_eur
            total_cost_b = cost_b_peak_eur
            saving_eur = total_cost_b - total_cost_a
            saving_pct = (saving_eur / total_cost_b) * 100.0

            # 5. Hard CV comfort & recovery headroom gates BEFORE financial threshold
            start_floor_c, min_comfort_c, floor_src = resolve_cv_lockout_floors(
                target_room_c=target_room,
                eco_room_temp_c=eco_room_temp_c,
                use_eco_floor=use_eco_floor,
            )
            cv_start_blocked = (not is_in_flight_continuation) and (room_temp_at_start < start_floor_c - 1e-6)
            cv_min_blocked = min_room_temp_lockout < min_comfort_c - 1e-6
            headroom_blocked = recovery_load_ratio >= RECOVERY_HEADROOM_MAX_LOAD_RATIO
            floor_lbl = f"Eco-grens {min_comfort_c:.1f}°C" if floor_src == "hp_eco_preset" else f"comfortgrens {min_comfort_c:.1f}°C"

            blocked_by: Optional[str] = None
            if cv_start_blocked:
                should_lock = False
                blocked_by = "cv_comfort_start"
                reason = (
                    f"CV comfortpoort: kamer bij start spitsblok ({room_temp_at_start:.1f}°C) onder "
                    f"startgrens ({start_floor_c:.1f}°C, {floor_lbl}, setpoint {target_room:.1f}°C); doordraaien."
                )
            elif cv_min_blocked:
                should_lock = False
                blocked_by = "cv_comfort_min"
                reason = (
                    f"CV comfortpoort: kamer zakt tijdens spitsblok naar {min_room_temp_lockout:.1f}°C "
                    f"(< {floor_lbl}); doordraaien."
                )
            elif headroom_blocked:
                should_lock = False
                blocked_by = "insufficient_recovery_headroom"
                reason = (
                    f"Onvoldoende inhaalcapaciteit bij kou: warmteverlies na spits vraagt reeds "
                    f"{recovery_load_ratio * 100.0:.0f}% van netto capaciteit (>= {RECOVERY_HEADROOM_MAX_LOAD_RATIO * 100.0:.0f}%); "
                    f"doordraaien (papieren besparing {saving_pct:.1f}%)."
                )
            elif saving_pct > eff_thresh:
                should_lock = True
                eco_note = f", {floor_lbl}" if floor_src == "hp_eco_preset" else ""
                reason = (
                    f"Spitsblok rendabel: {saving_pct:.1f}% netto besparing (> {eff_thresh:.1f}% drempel, "
                    f"€{saving_eur:.2f} op €{total_cost_b:.2f} spitslast; "
                    f"T_spits {avg_peak_temp:.1f}°C COP {avg_peak_cop:.2f} -> T_na {avg_post_temp:.1f}°C COP {avg_post_cop:.2f}, "
                    f"opstartstraf €{startup_penalty_eur:.2f}{eco_note})."
                )
            else:
                should_lock = False
                blocked_by = "below_saving_threshold"
                reason = (
                    f"Doordraaien voordeliger/gelijkwaardig: {saving_pct:.1f}% netto besparing (<= {eff_thresh:.1f}% drempel, "
                    f"€{saving_eur:.2f} op €{total_cost_b:.2f} spitslast; "
                    f"T_spits {avg_peak_temp:.1f}°C COP {avg_peak_cop:.2f} -> T_na {avg_post_temp:.1f}°C COP {avg_post_cop:.2f}, "
                    f"opstartstraf €{startup_penalty_eur:.2f})."
                )

            return LockoutEconomicsResult(
                should_lockout=should_lock,
                saving_pct=saving_pct,
                saving_eur=saving_eur,
                peak_block_cost_run_through_eur=cost_b_peak_eur,
                total_cost_block_eur=total_cost_a,
                total_cost_run_through_eur=total_cost_b,
                startup_penalty_eur=startup_penalty_eur,
                cv_kwh_peak_run_through=cv_kwh_peak_b,
                cv_kwh_recovery_block=cv_kwh_recovery_a + startup_waste_kwh,
                q_peak_th_kwh=q_peak_th_kwh,
                q_loss_saved_th_kwh=q_loss_saved_th_kwh,
                defrost_kwh_peak_avoided=defrost_kwh_peak_b,
                defrost_kwh_post_incurred=defrost_kwh_post_a,
                startup_surge_kwh=startup_surge_kwh,
                avg_peak_temp_c=avg_peak_temp,
                avg_post_temp_c=avg_post_temp,
                avg_peak_cop=avg_peak_cop,
                avg_post_cop=avg_post_cop,
                min_saving_pct=min_saving_pct,
                effective_threshold_pct=eff_thresh,
                basis="cv_ab_simulation",
                reason=reason,
                blocked_by=blocked_by,
                room_temp_at_start_c=room_temp_at_start,
                min_room_temp_lockout_c=min_room_temp_lockout,
                recovery_load_ratio=recovery_load_ratio,
                cold_start_defrost_kwh=cold_start_defrost_kwh,
                min_comfort_floor_c=min_comfort_c,
                start_comfort_floor_c=start_floor_c,
                comfort_floor_source=floor_src,
            )

    # Fallback when CV is idle / summer (SG1 primarily prevents autonomous DHW in peak):
    crest_prices = [float(prices_eur[k]) for k in range(h0, h1 + 1)]
    post_prices = [float(prices_eur[k]) for k in post_indices]
    crest_avg_p = sum(crest_prices) / len(crest_prices)
    post_avg_p = sum(post_prices) / len(post_prices)
    saving_pct = ((crest_avg_p - post_avg_p) / crest_avg_p) * 100.0 if crest_avg_p > 1e-4 else 0.0
    should_lock = saving_pct > eff_thresh
    ref_kwh = 1.0 * ((h1 - h0 + 1) * step_hours)
    saving_eur = (crest_avg_p - post_avg_p) * ref_kwh
    reason = (
        f"CV inactief in spits; prijsdaling na spits {saving_pct:.1f}% "
        f"(€{crest_avg_p:.3f} -> €{post_avg_p:.3f}/kWh, drempel {eff_thresh:.1f}%)."
    )
    return LockoutEconomicsResult(
        should_lockout=should_lock,
        saving_pct=saving_pct,
        saving_eur=saving_eur,
        peak_block_cost_run_through_eur=crest_avg_p * ref_kwh,
        total_cost_block_eur=post_avg_p * ref_kwh,
        total_cost_run_through_eur=crest_avg_p * ref_kwh,
        startup_penalty_eur=0.0,
        cv_kwh_peak_run_through=0.0,
        cv_kwh_recovery_block=0.0,
        q_peak_th_kwh=0.0,
        q_loss_saved_th_kwh=0.0,
        defrost_kwh_peak_avoided=0.0,
        defrost_kwh_post_incurred=0.0,
        startup_surge_kwh=0.0,
        avg_peak_temp_c=avg_peak_temp,
        avg_post_temp_c=avg_post_temp,
        avg_peak_cop=avg_peak_cop,
        avg_post_cop=avg_post_cop,
        min_saving_pct=min_saving_pct,
        effective_threshold_pct=eff_thresh,
        basis="price_spread_idle_cv",
        reason=reason,
    )


def optimize_peak_lockout_window(
    cand_start_idx: int,
    cand_end_idx: int,
    default_start_idx: int,
    default_end_idx: int,
    outdoor_temps_c: Sequence[float],
    prices_eur: Sequence[float],
    solar_kw: Sequence[float],
    unallocated_kw: Sequence[float],
    *,
    max_lockout_slots: int = 20,
    min_lockout_slots: int = 2,
    wind_speeds_ms: Optional[Sequence[float]] = None,
    solar_radiation_w_m2: Optional[Sequence[float]] = None,
    current_room_temp_c: Optional[float] = None,
    current_floor_temp_c: Optional[float] = None,
    target_room_temp_c: Optional[float] = None,
    eco_room_temp_c: Optional[float] = None,
    use_eco_floor: bool = DEFAULT_USE_HP_ECO_FLOOR,
    is_heating_enabled: bool = True,
    step_hours: float = 0.25,
    temp_power_model: Optional[TempPowerModel] = None,
    tariff_provider: Optional[Any] = None,
    act_params: Optional[Dict[str, Any]] = None,
    min_saving_pct: float = DEFAULT_MIN_LOCKOUT_SAVING_PCT,
    is_in_flight_continuation: bool = False,
    dhw_slots: Optional[Set[int]] = None,
    valid_slots: Optional[Set[int]] = None,
) -> Tuple[int, int, LockoutEconomicsResult]:
    """
    Economic + Comfort-Driven Lockout Window Optimizer (Layer 3).

    Searches contiguous sub-windows `[hs .. he]` inside `[cand_start_idx .. cand_end_idx]`
    (bounded by `min_lockout_slots <= len <= max_lockout_slots` and optional `valid_slots`)
    to maximize net euro saving (`saving_eur`) while satisfying ALL comfort, Eco-floor,
    recovery-headroom, and percentage-saving gates.

    Returns `(best_hs, best_he, best_econ)`:
      - When at least one feasible window passes all gates (`should_lockout=True`),
        returns the window maximizing `(saving_eur, saving_pct, avg_peak_price)`.
      - When no sub-window is feasible, returns `(default_start_idx, default_end_idx, default_econ)`
        so callers still receive a clear diagnostic explanation of why the peak was downgraded.
    """
    n_slots = len(outdoor_temps_c)
    c_start = max(0, int(cand_start_idx))
    c_end = min(n_slots - 1, int(cand_end_idx))
    d_start = max(0, min(n_slots - 1, int(default_start_idx))) if n_slots > 0 else 0
    d_end = max(d_start, min(n_slots - 1, int(default_end_idx))) if n_slots > 0 else -1

    params = act_params if act_params is not None else SpaceHeatingPolicy.get_active_parameters()
    tp_model = temp_power_model or TempPowerModel.from_dict(params.get("cv_temp_power_model"))

    # Pre-compute UA, gains, and single forward roll from slot 0..c_end once for O(1) prefix lookup.
    ua_slots: List[float] = []
    gains_kw: List[float] = []
    for i in range(n_slots):
        v_wind = float(wind_speeds_ms[i]) if (wind_speeds_ms and i < len(wind_speeds_ms)) else 0.0
        ua_slots.append(params["ua_kw_per_k"] + params["c_wind_kw_per_k_ms"] * max(0.0, v_wind - 2.0))
        if solar_radiation_w_m2 is not None and i < len(solar_radiation_w_m2):
            ghi_kw_m2 = max(0.0, float(solar_radiation_w_m2[i])) / 1000.0
        else:
            ghi_kw_m2 = max(0.0, float(solar_kw[i])) / SpaceHeatingPolicy.PV_KW_PER_KW_M2_GHI
        gains_kw.append(SpaceHeatingPolicy.INTERNAL_GAINS_KW + SpaceHeatingPolicy.SOLAR_APERTURE_M2 * ghi_kw_m2)

    mean_outdoor = (sum(float(t) for t in outdoor_temps_c) / n_slots) if n_slots > 0 else 10.0
    is_heating_season = (mean_outdoor < SpaceHeatingPolicy.SUMMER_LOCKOUT_OUTDOOR_C) and bool(is_heating_enabled)
    target_room = round(float(target_room_temp_c), 1) if target_room_temp_c is not None else SpaceHeatingPolicy.TARGET_ROOM_TEMP_C
    t_r0 = float(current_room_temp_c) if current_room_temp_c is not None else target_room
    t_f0 = float(current_floor_temp_c) if current_floor_temp_c is not None else (t_r0 + (1.5 if is_heating_season else -0.2))
    dhw_set = set(dhw_slots or set())
    emitter_kw_per_k = float(params.get("emitter_kw_per_k", SpaceHeatingPolicy.DAIKIN_EMITTER_KW_PER_K))
    base_max_heat_kw = float(params.get("max_heat_kw", SpaceHeatingPolicy.DAIKIN_MAX_HEAT_KW))

    roll_tr: List[float] = []
    roll_tf: List[float] = []
    if is_heating_season and n_slots > 0:
        tr_cur, tf_cur = t_r0, t_f0
        roll_limit = min(n_slots, max(c_end, d_start) + 1)
        for idx in range(roll_limit):
            roll_tr.append(tr_cur)
            roll_tf.append(tf_cur)
            t_out_i = float(outdoor_temps_c[idx])
            emp_s = tp_model.predict(t_out_i, fallback_params=params)
            cop_s = SpaceHeatingPolicy.calculate_cop(t_out_i)
            limits = (emitter_kw_per_k, max(base_max_heat_kw, emp_s.surge_kw * cop_s))
            tr_cur, tf_cur, _ = SpaceHeatingPolicy._simulate_slot(
                tr_cur, tf_cur, (idx not in dhw_set), target_room,
                gains_kw[idx], t_out_i, ua_slots[idx], step_hours, limits,
            )

    precomp: Dict[str, Any] = {
        "ua_slots": ua_slots,
        "gains_kw": gains_kw,
        "roll_tr": roll_tr,
        "roll_tf": roll_tf,
    }

    def _eval(hs: int, he: int) -> LockoutEconomicsResult:
        return evaluate_peak_lockout_economics(
            hard_start_idx=hs,
            hard_end_idx=he,
            outdoor_temps_c=outdoor_temps_c,
            prices_eur=prices_eur,
            solar_kw=solar_kw,
            unallocated_kw=unallocated_kw,
            wind_speeds_ms=wind_speeds_ms,
            solar_radiation_w_m2=solar_radiation_w_m2,
            current_room_temp_c=current_room_temp_c,
            current_floor_temp_c=current_floor_temp_c,
            target_room_temp_c=target_room_temp_c,
            eco_room_temp_c=eco_room_temp_c,
            use_eco_floor=use_eco_floor,
            is_heating_enabled=is_heating_enabled,
            step_hours=step_hours,
            temp_power_model=tp_model,
            tariff_provider=tariff_provider,
            act_params=params,
            min_saving_pct=min_saving_pct,
            is_in_flight_continuation=(is_in_flight_continuation and hs == 0),
            dhw_slots=dhw_set,
            _precomputed=precomp,
        )

    max_len = max(1, int(max_lockout_slots))
    min_len = max(1, min(max_len, int(min_lockout_slots)))

    # Build contiguous valid spans within [c_start..c_end]
    if valid_slots is not None:
        allowed = [k for k in range(c_start, c_end + 1) if k in valid_slots]
    else:
        allowed = list(range(c_start, c_end + 1))

    best_choice: Optional[Tuple[int, int, LockoutEconomicsResult, Tuple[float, float, float]]] = None

    if allowed:
        # Group allowed indices into contiguous runs
        spans: List[Tuple[int, int]] = []
        sp_s = allowed[0]
        sp_p = allowed[0]
        for k in allowed[1:]:
            if k == sp_p + 1:
                sp_p = k
            else:
                spans.append((sp_s, sp_p))
                sp_s = k
                sp_p = k
        spans.append((sp_s, sp_p))

        for sp_a, sp_b in spans:
            if is_in_flight_continuation:
                if sp_a != 0:
                    continue
                hs_candidates = [0]
                eff_min_len = 1
            else:
                hs_candidates = list(range(sp_a, sp_b - min_len + 2))
                eff_min_len = min_len

            for hs in hs_candidates:
                he_lo = hs + eff_min_len - 1
                he_hi = min(sp_b, hs + max_len - 1)
                for he in range(he_lo, he_hi + 1):
                    res = _eval(hs, he)
                    if res.should_lockout:
                        avg_p = sum(float(prices_eur[k]) for k in range(hs, he + 1)) / (he - hs + 1)
                        score = (round(res.saving_eur, 4), round(res.saving_pct, 2), round(avg_p, 4))
                        if best_choice is None or score > best_choice[3]:
                            best_choice = (hs, he, res, score)
                    elif res.blocked_by == "cv_comfort_min":
                        # Extending he further can only cool the room more; prune inner loop early
                        break

    if best_choice is not None:
        return best_choice[0], best_choice[1], best_choice[2]

    # No feasible window passed all gates -> return default crest diagnostics
    default_econ = _eval(d_start, d_end)
    return d_start, d_end, default_econ
