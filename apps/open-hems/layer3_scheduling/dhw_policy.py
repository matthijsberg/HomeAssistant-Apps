"""
Open HEMS — Daikin-first DHW Policy (ADR-006)
=============================================
Layer 3 Scheduling: pure, rule-based domestic hot water (DHW) policy.

The Daikin regulates the tank by itself (SG2: starts at setpoint - 10 K, stops at the setpoint).
Open HEMS only intervenes when it has to, with exactly two targets (50 °C and 60 °C):

  1. Peak lockout        hard lockout quarter                               -> forced_off (SG1)
  2. Finish running run  a run started by Open HEMS is below its target      -> keep heating
  3. Pre-heat (comfort)  forecast < 40 °C + margin inside a hard lockout     -> 50 °C at the cheapest start
                                                                               within the window before the peak
  4. Free electricity    effective price <= threshold                       -> 60 °C
  5. Boost               heat to 60 °C now clearly cheaper than at X        -> 60 °C
  6. Advance             heat to 50 °C now >= advance_margin cheaper than X  -> 50 °C
  7. Otherwise           the Daikin decides                                  -> normal (SG2)

Heat price = effective electricity price / COP(tank temperature, outdoor temperature of that quarter),
with the tank at 45 °C for a run to 50 °C and 55 °C for a run to 60 °C. X is the first quarter in which
the Daikin would start by itself according to the autonomous forecast. Rules 5 and 6 only fire when the
current quarter is among the cheapest quarters before X.

The published plan is the rollout of the same rules over the horizon with the P50 tap profile, so plan
and execution cannot drift apart. Evidence and numbers: docs/adr/ADR-006-daikin-first-dhw-policy.md and
scripts/backtest_dhw_policies.py. No I/O, no Home Assistant entities, no actuation.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from models.physics import (
    dhw_cop,
    dhw_electric_power_kw,
    dhw_step,
    calculate_measured_cv_cop,
    cv_cold_start_waste_kwh,
)
from layer3_scheduling.dhw_financials import calculate_slot_financials
from layer3_scheduling.dhw_specs import DhwTankSpec
from layer3_scheduling.tariff_provider import TariffProvider

AMS_TZ = ZoneInfo("Europe/Amsterdam")
DT_H = 0.25
T_AMB_C = 18.0
NORMAL_RUN_COP_TANK_C = 45.0     # mean tank temperature of a run to 50 °C
BOOST_RUN_COP_TANK_C = 55.0      # mean tank temperature of a run to 60 °C

MODE_NORMAL = "normal"
MODE_FORCED_ON = "forced_on"     # SG4 with a software stop at 50 °C
MODE_MAX_ON = "max_on"           # SG4 up to the Daikin maximum (60 °C)
MODE_FORCED_OFF = "forced_off"   # SG1 peak lockout

# Run kinds
PREHEAT, ADVANCE, BOOST, BOOST_FREE, IN_FLIGHT = "preheat", "advance", "boost", "boost_free", "in_flight"


def _clamp(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(v):
        return default
    return max(lo, min(hi, v))


@dataclass(frozen=True)
class DhwPolicyParams:
    """All tunables of the Daikin-first policy (ADR-006 §7). Zero magic numbers in the rules."""
    preheat_margin_c: float = 1.0               # forecast below 40 + margin inside a hard lockout triggers a pre-heat
    preheat_window_hours: float = 4.0           # the pre-heat start is chosen within this window before the peak
    boost_max_start_temp_c: float = 57.0        # no boost on a (nearly) full tank
    boost_standby_factor: float = 0.05          # extra standby loss of a 60 °C tank, as a fraction of the heat price
    boost_margin_eur_per_kwh_th: float = 0.005  # minimum advantage per kWh heat (prevents flutter)
    advance_margin: Optional[float] = 0.10      # advance to 50 °C when heat is this fraction cheaper (None: off)
    advance_max_start_temp_c: float = 47.0      # only advance when at least ~3 K can be added
    free_price_eur_per_kwh: Optional[float] = 0.0  # effective price at/below which heating to 60 °C is free (None: off)
    sg4_release_hysteresis_c: float = 0.2       # a run is finished at target - hysteresis

    @property
    def preheat_window_slots(self) -> int:
        return max(1, int(round(self.preheat_window_hours * 4)))

    @classmethod
    def from_config(cls, cfg: Optional[Dict[str, Any]] = None) -> "DhwPolicyParams":
        """Reads cfg['dhw_policy'] with the bounds of SETTINGS_SPEC; invalid values fall back to the defaults."""
        values = effective_settings(cfg)
        return cls(**{k: values[k] for k in POLICY_PARAM_KEYS})


# ---------------------------------------------------------------------------------------------
# Settings: one table for config reading, API validation (/api/settings) and the Layer 4 supervisor
# ---------------------------------------------------------------------------------------------

# key: (default, lower bound, upper bound, nullable)
SETTINGS_SPEC: Dict[str, Tuple[Optional[float], float, float, bool]] = {
    "preheat_margin_c": (1.0, 0.0, 5.0, False),
    "preheat_window_hours": (4.0, 0.5, 12.0, False),
    "boost_max_start_temp_c": (57.0, 45.0, 59.0, False),
    "boost_standby_factor": (0.05, 0.0, 0.5, False),
    "boost_margin_eur_per_kwh_th": (0.005, 0.0, 0.10, False),
    "advance_margin": (0.10, 0.0, 1.0, True),
    "advance_max_start_temp_c": (47.0, 40.0, 49.0, False),
    "free_price_eur_per_kwh": (0.0, -1.0, 0.10, True),
    "sg4_release_hysteresis_c": (0.2, 0.0, 1.0, False),
    "sg4_no_effect_timeout_min": (10.0, 3.0, 60.0, False),   # Layer 4 supervisor
    "sg4_no_effect_cooldown_min": (60.0, 0.0, 240.0, False),  # Layer 4 supervisor
}
POLICY_PARAM_KEYS = (
    "preheat_margin_c", "preheat_window_hours", "boost_max_start_temp_c", "boost_standby_factor",
    "boost_margin_eur_per_kwh_th", "advance_margin", "advance_max_start_temp_c", "free_price_eur_per_kwh",
    "sg4_release_hysteresis_c",
)
DHW_ENGINES = ("daikin_first", "dp")


def effective_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """All dhw_policy settings with defaults applied and out-of-range values clamped (lenient: config reading)."""
    c = (cfg or {}).get("dhw_policy", {}) or {}
    out: Dict[str, Any] = {}
    for key, (default, lo, hi, nullable) in SETTINGS_SPEC.items():
        if key in c and c[key] is None and nullable:
            out[key] = None
        else:
            out[key] = _clamp(c.get(key), float(default) if default is not None else 0.0, lo, hi)
    engine = str(c.get("engine", "daikin_first"))
    out["engine"] = engine if engine in DHW_ENGINES else "daikin_first"
    return out


def validate_settings_update(update: Dict[str, Any]) -> Dict[str, Any]:
    """Strict validation of a dhw_policy update from the API. Raises ValueError with a Dutch message."""
    if not isinstance(update, dict):
        raise ValueError("dhw_policy moet een object zijn")
    clean: Dict[str, Any] = {}
    for key, value in update.items():
        if key == "engine":
            if value not in DHW_ENGINES:
                raise ValueError(f"engine moet een van {', '.join(DHW_ENGINES)} zijn")
            clean[key] = value
            continue
        if key not in SETTINGS_SPEC:
            raise ValueError(f"Onbekende instelling dhw_policy.{key}")
        _, lo, hi, nullable = SETTINGS_SPEC[key]
        if value is None:
            if not nullable:
                raise ValueError(f"dhw_policy.{key} mag niet leeg zijn")
            clean[key] = None
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"dhw_policy.{key} moet een getal zijn")
        if math.isnan(v) or not (lo <= v <= hi):
            raise ValueError(f"dhw_policy.{key} moet tussen {lo:g} en {hi:g} liggen")
        clean[key] = round(v, 4)
    return clean


@dataclass
class PolicyInputs:
    """Per-horizon inputs, precomputed once per plan run (or once per backtest period)."""
    dts: List[datetime]
    labels: List[str]
    outdoor_temp_c: List[float]
    tap_p50_kwh: List[float]
    p_eff: List[float]           # effective EUR/kWh_el of a nominal DHW run (solar surplus at export value)
    hard: Set[int]
    spec: DhwTankSpec
    model_parameters: Dict[str, Any]
    ua_w_per_k: float
    tariff_provider: TariffProvider
    price_all_in: List[float] = field(default_factory=list)
    solar_kw: List[float] = field(default_factory=list)
    unallocated_kw: List[float] = field(default_factory=list)
    suppressed_forced: Set[int] = field(default_factory=set)
    is_space_heating_enabled: bool = True

    @property
    def n(self) -> int:
        return len(self.dts)

    @property
    def c_tank(self) -> float:
        return self.spec.thermal_capacity_kwh_per_k

    @classmethod
    def from_slots(
        cls,
        slots: List[Any],
        hard_slots: Set[int],
        spec: DhwTankSpec,
        dhw_model: Any,
        tariff_provider: TariffProvider,
        model_parameters: Optional[Dict[str, Any]] = None,
        suppressed_forced_slots: Optional[Set[int]] = None,
        is_space_heating_enabled: bool = True,
    ) -> "PolicyInputs":
        mp = model_parameters or {}
        dts, labels, touts, taps, peffs, prices, solars, unallocs = [], [], [], [], [], [], [], []
        for k, s in enumerate(slots):
            dt = getattr(s, "dt")
            local = dt.astimezone(AMS_TZ) if dt.tzinfo else dt
            t_out = float(getattr(s, "outdoor_temp_c", getattr(s, "outdoor_temp", 10.0)))
            price = float(getattr(s, "price_all_in", 0.25))
            solar = float(getattr(s, "solar_kw", 0.0))
            unalloc = float(getattr(s, "unallocated_kw", 0.30))
            kw = dhw_electric_power_kw(50.0, t_out, params=mp)
            dts.append(dt)
            labels.append(str(getattr(s, "label", local.strftime("%H:%M"))))
            touts.append(t_out)
            taps.append(float(dhw_model.get_learned_tap_kwh_th(local.weekday(), local.hour * 4 + local.minute // 15)))
            peffs.append(calculate_slot_financials(solar, unalloc, kw, price, DT_H, tariff_provider)[3])
            prices.append(price)
            solars.append(solar)
            unallocs.append(unalloc)
        return cls(dts=dts, labels=labels, outdoor_temp_c=touts, tap_p50_kwh=taps, p_eff=peffs, hard=set(hard_slots),
                   spec=spec, model_parameters=mp, ua_w_per_k=float(dhw_model.get_tank_ua()), tariff_provider=tariff_provider,
                   price_all_in=prices, solar_kw=solars, unallocated_kw=unallocs,
                   suppressed_forced=set(suppressed_forced_slots or set()),
                   is_space_heating_enabled=bool(is_space_heating_enabled))


def tank_step(inp: PolicyInputs, t_c: float, heat_on: bool, stop_c: float, j: int, tap_kwh: float) -> Tuple[float, float, bool]:
    """One quarter of the canonical tank balance (models.physics.dhw_step) plus the electric energy used.
    Returns (next temperature, kWh_el, stop temperature reached within this quarter)."""
    t_out = inp.outdoor_temp_c[j]
    p_el = dhw_electric_power_kw(t_c, t_out, params=inp.model_parameters)
    raw = p_el * dhw_cop(t_c, t_out, params=inp.model_parameters) * DT_H
    q = min(raw, max(0.0, (stop_c - t_c) * inp.c_tank)) if (heat_on and t_c < stop_c) else 0.0
    kwh_el = (q / raw) * p_el * DT_H if raw > 0 else 0.0
    t_next = dhw_step(t_c, 1.0 if q > 0 else 0.0, tap_kwh, t_out, DT_H,
                      spec={"thermal_capacity_kwh_per_k": inp.c_tank, "ua_w_per_k": inp.ua_w_per_k, "heat_pump_power_kw": p_el},
                      params=inp.model_parameters, t_max_c=stop_c if q > 0 else max(stop_c, t_c), t_amb_c=T_AMB_C)
    return t_next, kwh_el, heat_on and q < raw - 1e-9


class DaikinTank:
    """The Daikin as seen by the policy: thermostat demand latch under SG2, SG1 blocks, SG4 forces heating."""

    def __init__(self, inp: PolicyInputs, t0_c: float, latch: bool = False, tap_factor: float = 1.0):
        self.inp = inp
        self.t_c = float(t0_c)
        self.latch = bool(latch)
        self.tap_factor = tap_factor

    def step(self, j: int, mode: str, stop_c: Optional[float]) -> Tuple[float, bool]:
        """Advances one quarter; returns (kWh_el, heating)."""
        spec = self.inp.spec
        if self.t_c <= spec.target_setpoint_c - spec.auto_start_delta_c + 1e-6:
            self.latch = True
        if mode == MODE_FORCED_OFF:
            heat_on, stop = False, spec.target_setpoint_c
        elif mode in (MODE_FORCED_ON, MODE_MAX_ON):
            heat_on, stop = True, min(spec.boost_setpoint_c, stop_c if stop_c is not None else spec.boost_setpoint_c)
        else:
            heat_on, stop = self.latch, spec.target_setpoint_c
        t_next, kwh_el, reached = tank_step(self.inp, self.t_c, heat_on, stop, j, self.inp.tap_p50_kwh[j] * self.tap_factor)
        if heat_on and ((reached and stop >= spec.target_setpoint_c) or t_next >= spec.target_setpoint_c):
            self.latch = False
        self.t_c = t_next
        return kwh_el, kwh_el > 1e-6


def forecast_autonomous(inp: PolicyInputs, k: int, t_c: float, latch: bool, horizon: int) -> Tuple[List[float], List[bool]]:
    """'Daikin autonomous' from quarter k: P50 tap profile, SG1 in hard lockouts. Returns (temperatures, heating)."""
    spec = inp.spec
    start_c = spec.target_setpoint_c - spec.auto_start_delta_c
    temps, heat = [t_c], []
    on = latch
    for j in range(k, min(k + horizon, inp.n)):
        if t_c <= start_c + 1e-6:
            on = True
        h = on and j not in inp.hard
        t_c, _, reached = tank_step(inp, t_c, h, spec.target_setpoint_c, j, inp.tap_p50_kwh[j])
        if h and reached:
            on = False
        heat.append(h)
        temps.append(t_c)
    return temps, heat


def slots_to_heat(inp: PolicyInputs, t_from: float, t_to: float, j: int) -> int:
    t_out = inp.outdoor_temp_c[j]
    rate = dhw_electric_power_kw(t_from, t_out, params=inp.model_parameters) * dhw_cop(t_from, t_out, params=inp.model_parameters) * DT_H
    return max(1, math.ceil(max(0.0, t_to - t_from) * inp.c_tank / max(rate, 0.1)))


@dataclass
class DhwDecision:
    mode: str                     # normal | forced_on | max_on | forced_off
    target_temp_c: Optional[float]
    rule: str                     # peak_lockout | continue | preheat | free | boost | advance | daikin
    reason: str


class DhwPolicy:
    """Stateful rule evaluator (the only state is the run Open HEMS started). One instance per rollout."""

    CV_BREAK_SUMMER_OUTDOOR_C = 16.0
    MIN_ECONOMIC_RUN_SAVING_EUR = 0.02

    def __init__(
        self,
        inp: PolicyInputs,
        params: Optional[DhwPolicyParams] = None,
        horizon: Optional[int] = None,
        vetoed_economic_starts: Optional[Set[int]] = None,
    ):
        self.inp = inp
        self.p = params or DhwPolicyParams()
        self.horizon = horizon or inp.n
        self.vetoed_economic_starts: Set[int] = set(vetoed_economic_starts or set())
        self.commit: Optional[Tuple[str, float, float]] = None   # (kind, target °C, reference heat price)
        self.events: Dict[str, int] = {PREHEAT: 0, ADVANCE: 0, BOOST: 0, BOOST_FREE: 0}
        self._tp_model: Optional[Any] = None

    def _get_tp_model(self) -> Any:
        if self._tp_model is None:
            from layer2_calibration.temp_power_model import TempPowerModel
            self._tp_model = TempPowerModel.from_dict(self.inp.model_parameters.get("cv_temp_power_model"))
        return self._tp_model

    def cv_break_cost_eur(self, j: int) -> float:
        """Physical CV latch-break cost (€) incurred by starting a new SG4 DHW run (turns CV master OFF).
        Pure first-principles load continuity: €0.00 when heating is off, in summer, or when building
        net heat loss is already below the Daikin's modulation floor (pump is already cycling on/off).
        Scales smoothly up to 100% as building demand exceeds the modulation floor (continuous winter run)."""
        if not self.inp.is_space_heating_enabled or j < 0 or j >= self.inp.n:
            return 0.0
        t_out = float(self.inp.outdoor_temp_c[j])
        if t_out >= self.CV_BREAK_SUMMER_OUTDOOR_C:
            return 0.0
        cop_cv = calculate_measured_cv_cop(t_out)
        emp = self._get_tp_model().predict(t_out, fallback_params=self.inp.model_parameters)
        ua_kw = float((self.inp.model_parameters.get("building") or {}).get("ua_base_w_per_k", 310.0)) / 1000.0
        q_loss_net_kw = max(0.0, ua_kw * max(0.0, 20.0 - t_out) - 0.68)
        q_mod_floor_kw = max(0.5, float(emp.floor_kw) * cop_cv)
        # If building heat loss <= modulation floor, Daikin is already cycling -> breaking latch adds 0 extra stop
        if q_loss_net_kw <= q_mod_floor_kw:
            return 0.0
        continuity_weight = min(1.0, (q_loss_net_kw - q_mod_floor_kw) / max(0.5, 0.5 * q_mod_floor_kw))
        decay_slots = max(0.5, float((self.inp.model_parameters.get("heat_pump") or {}).get("surge_decay_slots", 1.5)))
        delta_kw = max(0.0, float(emp.surge_kw) - float(emp.steady_kw))
        surge_extra_kwh = (delta_kw + sum(delta_kw * math.exp(-k / decay_slots) for k in range(1, 5))) * DT_H if delta_kw > 1e-6 else 0.0
        waste_kwh = continuity_weight * cv_cold_start_waste_kwh(
            t_out_c=t_out,
            startup_surge_extra_kwh=surge_extra_kwh,
            cop_cv=cop_cv,
            defrost_extra_kwh=emp.defrost_extra_kwh,
        )
        if waste_kwh <= 1e-6:
            return 0.0
        sol_j = self.inp.solar_kw[j] if j < len(self.inp.solar_kw) else 0.0
        unalloc_j = self.inp.unallocated_kw[j] if j < len(self.inp.unallocated_kw) else 0.30
        pr_j = self.inp.price_all_in[j] if j < len(self.inp.price_all_in) else self.inp.p_eff[j]
        _, _, _, eff_p_cv = calculate_slot_financials(sol_j, unalloc_j, max(1.0, emp.surge_kw), pr_j, DT_H, self.inp.tariff_provider)
        return max(0.0, waste_kwh * eff_p_cv)

    def _eval_contiguous_run(
        self,
        start_k: int,
        t_start: float,
        t_target: float,
        stop_on_price_ref: Optional[float] = None,
    ) -> Tuple[int, float, float, float, bool, bool]:
        """Simulates a contiguous DHW heating run from start_k to t_target.
        When stop_on_price_ref is given, mirrors Rule 2 by stopping if a later slot's
        marginal heat_price exceeds stop_on_price_ref (cheap-window bounded boost).
        Returns (n_slots, kwh_el, cost_eur, q_added_kwh_th, reached_or_useful, reached_full)."""
        inp, p = self.inp, self.p
        stop_thresh = t_target - p.sg4_release_hysteresis_c
        if t_start >= stop_thresh:
            return 0, 0.0, 0.0, 0.0, False, False
        t_cur = float(t_start)
        n_slots = 0
        kwh_el = 0.0
        cost_eur = 0.0
        q_added = 0.0
        j = start_k
        while j < inp.n and t_cur < stop_thresh and n_slots < 16:
            if j in inp.hard or j in inp.suppressed_forced:
                break
            if stop_on_price_ref is not None and n_slots > 0 and inp.p_eff[j] > inp.p_eff[start_k] + 0.02:
                break
            t_out_j = inp.outdoor_temp_c[j]
            p_el_j = dhw_electric_power_kw(t_cur, t_out_j, params=inp.model_parameters)
            cop_j = dhw_cop(t_cur, t_out_j, params=inp.model_parameters)
            raw_q = p_el_j * cop_j * DT_H
            q_j = min(raw_q, max(0.0, (t_target - t_cur) * inp.c_tank))
            t_next, kwh_j, reached = tank_step(inp, t_cur, True, t_target, j, inp.tap_p50_kwh[j])
            if kwh_j > 0.0:
                sol_j = inp.solar_kw[j] if j < len(inp.solar_kw) else 0.0
                unalloc_j = inp.unallocated_kw[j] if j < len(inp.unallocated_kw) else 0.30
                pr_j = inp.price_all_in[j] if j < len(inp.price_all_in) else inp.p_eff[j]
                c_j = calculate_slot_financials(sol_j, unalloc_j, kwh_j / DT_H, pr_j, DT_H, inp.tariff_provider)[0]
                cost_eur += c_j
                kwh_el += kwh_j
                q_added += q_j
            n_slots += 1
            t_cur = t_next
            j += 1
            if reached or t_cur >= stop_thresh:
                return n_slots, kwh_el, cost_eur, q_added, True, True
        reached_full = (t_cur >= stop_thresh)
        useful = reached_full or (stop_on_price_ref is not None and q_added >= 0.30)
        return n_slots, kwh_el, cost_eur, q_added, useful, reached_full

    def _effective_run_heat_price(
        self,
        start_k: int,
        t_start: float,
        t_target: float,
        until_idx: int,
        include_cv_break: bool = True,
        stop_on_price_ref: Optional[float] = None,
        require_full: bool = False,
    ) -> float:
        """Exact EUR/kWh_th of a contiguous run at start_k replacing heat needed at until_idx,
        accounting for real start->target COP, exact solar valuation, time-accurate standby loss,
        and (for new SG4 starts) physical CV latch-break cost."""
        n_s, _, cost_eur, q_added, useful, reached_full = self._eval_contiguous_run(
            start_k, t_start, t_target, stop_on_price_ref=stop_on_price_ref
        )
        if not useful or (require_full and not reached_full) or n_s == 0 or q_added <= 0.05:
            return math.inf
        hold_h = max(0.0, (until_idx - start_k) * DT_H)
        eff_dt_rise = min(max(0.0, t_target - t_start), q_added / max(0.1, self.inp.c_tank))
        q_standby_extra = self.inp.ua_w_per_k * 0.5 * eff_dt_rise * hold_h / 1000.0
        q_net = max(0.1, q_added - q_standby_extra)
        extra_cv = self.cv_break_cost_eur(start_k) if include_cv_break else 0.0
        return (cost_eur + extra_cv) / q_net

    def _is_contiguous_cheapest(
        self,
        k: int,
        until_idx: int,
        t_start: float,
        t_target: float,
        include_cv_break: bool = True,
        stop_on_price_ref: Optional[float] = None,
    ) -> bool:
        """True iff starting a contiguous run at k is within €0.005/kWh_th of the best apples-to-apples
        contiguous start in [k, until_idx), preferring the earliest slot inside an equal-price cheap valley
        and never letting a truncated partial tail beat a full charge."""
        _, _, _, _, useful_k, full_k = self._eval_contiguous_run(
            k, t_start, t_target, stop_on_price_ref=stop_on_price_ref
        )
        if not useful_k:
            return False
        c_k = self._effective_run_heat_price(
            k, t_start, t_target, until_idx, include_cv_break=include_cv_break,
            stop_on_price_ref=stop_on_price_ref, require_full=full_k,
        )
        if not math.isfinite(c_k):
            return False
        for s in range(k + 1, min(until_idx, self.inp.n)):
            if s in self.inp.hard or s in self.inp.suppressed_forced:
                continue
            c_s = self._effective_run_heat_price(
                s, t_start, t_target, until_idx, include_cv_break=include_cv_break,
                stop_on_price_ref=stop_on_price_ref, require_full=full_k,
            )
            if c_s < c_k - 0.005:
                return False
        return True

    # -- heat prices ---------------------------------------------------------------------------
    def heat_price(self, j: int, t_to: float) -> float:
        """EUR per kWh heat of a run to t_to in quarter j."""
        t_tank = BOOST_RUN_COP_TANK_C if t_to > self.inp.spec.target_setpoint_c else NORMAL_RUN_COP_TANK_C
        return self.inp.p_eff[j] / dhw_cop(t_tank, self.inp.outdoor_temp_c[j], params=self.inp.model_parameters)

    def _is_free(self, j: int) -> bool:
        return self.p.free_price_eur_per_kwh is not None and self.inp.p_eff[j] <= self.p.free_price_eur_per_kwh

    def _beats(self, c_now: float, ref: float) -> bool:
        return c_now * (1.0 + self.p.boost_standby_factor) + self.p.boost_margin_eur_per_kwh_th < ref

    def _cheapest(self, k: int, until: int, n: int, t_to: float) -> bool:
        ranked = sorted(range(k, until), key=lambda j: self.heat_price(j, t_to))
        return k in set(ranked[:n])

    def _start(self, kind: str, target_c: float, ref: float, rule: str, reason: str) -> DhwDecision:
        self.commit = (kind, target_c, ref)
        if kind in self.events:
            self.events[kind] += 1
        t60 = self.inp.spec.boost_setpoint_c
        return DhwDecision(MODE_MAX_ON if target_c >= t60 else MODE_FORCED_ON, target_c, rule, reason)

    def start_in_flight(self, target_c: float) -> None:
        """Seeds the rollout with the run Layer 4 is executing (read-only view of the in-flight commitment)."""
        target = float(target_c)
        self.commit = (IN_FLIGHT, target, math.inf)

    def _post_50_boost_ref(self, k: int, t_c: float, end: int) -> Optional[float]:
        """Reference heat price of the next required Daikin/preheat run AFTER reaching 50 °C from (k, t_c),
        only if the current slot is also among the cheapest slots before that run (no cheaper midday/solar window)."""
        inp, p, spec = self.inp, self.p, self.inp.spec
        t50, t60 = spec.target_setpoint_c, spec.boost_setpoint_c
        k50 = min(end, k + (slots_to_heat(inp, t_c, t50, k) if t_c < t50 else 0))
        if k50 >= end:
            return None
        temps50, heat50 = forecast_autonomous(inp, k50, max(t_c, t50), False, end - k50)
        x50 = next((j for j in range(k50, end) if heat50[j - k50]), None)
        comfort_c = max(spec.comfort_min_temp_c, t50 - spec.auto_start_delta_c + p.preheat_margin_c)
        dip50 = next((j for j in range(k50, end) if j in inp.hard and temps50[j - k50] < comfort_c), None)

        ref_candidates: List[Tuple[int, float]] = []
        if x50 is not None and x50 > k:
            t_x = min(t50 - spec.auto_start_delta_c, temps50[x50 - k50])
            n = slots_to_heat(inp, t_x, t50, x50)
            run = range(x50, min(x50 + n, end))
            if run:
                ref_candidates.append((x50, sum(self.heat_price(j, t50) for j in run) / len(run)))

        if dip50 is not None:
            peak_start50 = dip50
            while peak_start50 - 1 >= k50 and (peak_start50 - 1) in inp.hard:
                peak_start50 -= 1
            if peak_start50 > k:
                min_adv_c = min(p.advance_max_start_temp_c, t50 - 3.0)
                best_pre: Optional[float] = None
                for s in range(max(k50, peak_start50 - p.preheat_window_slots), peak_start50):
                    if temps50[s - k50] > min_adv_c:
                        continue
                    n = slots_to_heat(inp, temps50[s - k50], t50, s)
                    if s + n > peak_start50 or any(j in inp.hard for j in range(s, s + n)):
                        continue
                    c = sum(self.heat_price(j, t50) for j in range(s, s + n)) / n
                    if best_pre is None or c < best_pre:
                        best_pre = c
                if best_pre is not None:
                    ref_candidates.append((peak_start50, best_pre))

        if not ref_candidates:
            return None
        # Choose the earliest required intervention after k50 (or highest cost if same boundary)
        ref_candidates.sort(key=lambda item: (item[0], -item[1]))
        until_idx, ref_val = ref_candidates[0]
        n_boost = slots_to_heat(inp, max(t_c, t50), t60, k)
        if not self._cheapest(k, until_idx, n_boost, t60):
            return None
        # Stopping at t50 forces a second separate DHW start later (piping/coil heat-up overhead ~8%)
        return ref_val * 1.08

    # -- the rules -----------------------------------------------------------------------------
    def decide(self, k: int, t_c: float, latch: bool) -> DhwDecision:
        inp, p, spec = self.inp, self.p, self.inp.spec
        t50, t60 = spec.target_setpoint_c, spec.boost_setpoint_c
        lbl = inp.labels
        end = min(k + self.horizon, inp.n)

        # 1. Peak lockout
        if k in inp.hard:
            self.commit = None
            return DhwDecision(MODE_FORCED_OFF, None, "peak_lockout", "Spitsblok: Daikin geblokkeerd (Smart Grid-stand 1)")

        # 1b. Externally suppressed forced/max DHW window (manual override)
        if k in inp.suppressed_forced:
            self.commit = None
            return DhwDecision(MODE_NORMAL, None, "daikin", "Handmatige override actief: tapwatersturing onderdrukt")

        # 2. Finish the run Open HEMS started (upgrade 50 -> 60 °C seamlessly on the same SG4 relay if boost pays)
        if self.commit:
            kind, target_c, ref = self.commit
            if target_c <= t50 and t_c < p.boost_max_start_temp_c and k not in self.vetoed_economic_starts:
                ref50 = self._post_50_boost_ref(k, t_c, end)
                if self._is_free(k) or (ref50 is not None and self._beats(self.heat_price(k, t60), ref50)):
                    target_c = t60
                    ref = ref50 if ref50 is not None else ref
                    self.commit = (kind, target_c, ref)
            can_bridge_slot = (
                k + 1 < end
                and (k + 1) not in inp.hard
                and (k + 1) not in inp.suppressed_forced
                and self.heat_price(k, t60) <= ref
                and self._beats(self.heat_price(k + 1, t60), ref)
            )
            still_wanted = (
                kind in (PREHEAT, ADVANCE, IN_FLIGHT)
                or self._beats(self.heat_price(k, t60), ref)
                or can_bridge_slot
                or self._is_free(k)
            )
            if t_c < target_c - p.sg4_release_hysteresis_c and still_wanted:
                mode = MODE_MAX_ON if target_c >= t60 else MODE_FORCED_ON
                return DhwDecision(mode, target_c, "continue", f"Lopende run naar {target_c:.0f} °C afmaken")
            self.commit = None

        temps, heat = forecast_autonomous(inp, k, t_c, latch, self.horizon)
        ref_cost: Optional[float] = None
        ref_label = ""
        horizon_end = end

        # 3. Pre-heat before a peak in which the tank would drop below 40 °C + margin
        comfort_c = max(spec.comfort_min_temp_c, t50 - spec.auto_start_delta_c + p.preheat_margin_c)
        dip = next((j for j in range(k, end) if j in inp.hard and temps[j - k] < comfort_c), None)

        if dip is None:
            first_peak_start = next((j for j in range(k, end) if j in inp.hard), None)
            if first_peak_start is not None and first_peak_start > k:
                peak_end = first_peak_start
                while peak_end < end and peak_end in inp.hard:
                    peak_end += 1
                temps50, _ = forecast_autonomous(inp, first_peak_start, t50, False, peak_end - first_peak_start)
                if temps50 and min(temps50) < comfort_c:
                    dip = first_peak_start

        if dip is not None:
            peak_start = dip
            while peak_start - 1 >= k and (peak_start - 1) in inp.hard:
                peak_start -= 1

            peak_end = dip
            while peak_end < end and peak_end in inp.hard:
                peak_end += 1

            horizon_end = peak_start

            # Dynamically calculate exact required temperature to bridge the peak comfort dip
            temps50, _ = forecast_autonomous(inp, peak_start, t50, False, peak_end - peak_start)
            min_temp_in_peak = min(temps50) if temps50 else t50
            drop = max(0.0, t50 - min_temp_in_peak)
            req_t = max(t50, min(t60, round(comfort_c + drop + 1.0, 1)))

            if t_c >= req_t - p.sg4_release_hysteresis_c:
                dip = None
            else:
                best: Optional[Tuple[float, int]] = None
                for s in range(max(k, peak_start - p.preheat_window_slots), peak_start):
                    if s in inp.hard or s in inp.suppressed_forced:
                        continue
                    n_s, _, c_eur, q_add, _, reached_full = self._eval_contiguous_run(s, temps[s - k], req_t)
                    if not reached_full or s + n_s > peak_start or q_add <= 0.05:
                        continue
                    c = c_eur / q_add
                    if best is None or c < best[0] - 0.002:
                        best = (c, s)
                if best is None:
                    best = (self.heat_price(k, req_t), k)
                ref_cost, ref_label = best[0], f"de voorverwarmrun vóór de spits van {lbl[peak_start]}"

                if best[1] == k and t_c < req_t - p.sg4_release_hysteresis_c:
                    boost_pays = self._is_free(k)
                    target = t60 if boost_pays else req_t
                    return self._start(PREHEAT, target, ref_cost, "preheat",
                                       f"Voorverwarmen naar {target:.0f} °C: zonder ingreep zakt het vat in de spits van "
                                       f"{lbl[peak_start]} onder {comfort_c:.0f} °C; nu is warmte het goedkoopst "
                                       f"(€{best[0]:.3f}/kWh)")

        if dip is None:
            x = next((j for j in range(k, end) if heat[j - k]), None)
            if x is not None:
                t_x = min(t50 - spec.auto_start_delta_c, temps[x - k])
                # Autonomous SG2 DHW does NOT break CV latch -> include_cv_break=False
                c_auto = self._effective_run_heat_price(x, t_x, t50, x, include_cv_break=False)
                if not math.isfinite(c_auto):
                    n = slots_to_heat(inp, t_x, t50, x)
                    run = range(x, min(x + n, end))
                    c_auto = sum(self.heat_price(j, t50) for j in run) / max(1, len(run))
                ref_cost = c_auto
                ref_label, horizon_end = f"de Daikin-run om {lbl[x]}", x

        # 4–6. Heat early when heat is cheap
        if t_c >= p.boost_max_start_temp_c:
            return DhwDecision(MODE_NORMAL, None, "daikin", "Vat (bijna) vol: de Daikin regelt zelf")
        if self._is_free(k):
            return self._start(BOOST_FREE, t60, ref_cost if ref_cost is not None else -math.inf, "free",
                               f"Doorstoken naar 60 °C: stroom is gratis (effectief €{inp.p_eff[k]:.3f}/kWh)")
        if ref_cost is None or horizon_end <= k:
            return DhwDecision(MODE_NORMAL, None, "daikin", "Geen run van de Daikin binnen de horizon: niets te doen")
        if k in self.vetoed_economic_starts:
            return DhwDecision(MODE_NORMAL, None, "daikin", "Geen ingreep: rollout-controle bevestigt dat autonoom voordeliger is")

        # Rule 5: Cold-start economic boost to 60 °C (NO fake 1.08x continuation bonus on cold starts!
        # Includes time-accurate standby loss over (horizon_end - k) + physical CV latch-break cost.)
        c_boost_eff = self._effective_run_heat_price(
            k, t_c, t60, horizon_end, include_cv_break=True, stop_on_price_ref=ref_cost
        )
        if (
            math.isfinite(c_boost_eff)
            and self._beats(self.heat_price(k, t60), ref_cost)
            and c_boost_eff + p.boost_margin_eur_per_kwh_th < ref_cost
            and self._is_contiguous_cheapest(
                k, horizon_end, t_c, t60, include_cv_break=True, stop_on_price_ref=ref_cost
            )
        ):
            return self._start(BOOST, t60, ref_cost, "boost",
                               f"Doorstoken naar 60 °C: warmte €{c_boost_eff:.3f}/kWh (incl. verlies/CV) tegen €{ref_cost:.3f} voor {ref_label}")

        # Rule 6: Advance to setpoint (only blocked if a hard lockout sits BEFORE the autonomous run X)
        min_adv_start_c = min(p.advance_max_start_temp_c, t50 - 3.0)
        lockout_before_x = any(k < j < horizon_end for j in inp.hard)
        if p.advance_margin is not None and t_c <= min_adv_start_c and not lockout_before_x:
            c_adv_eff = self._effective_run_heat_price(k, t_c, t50, horizon_end, include_cv_break=True)
            if (
                math.isfinite(c_adv_eff)
                and c_adv_eff * (1.0 + p.advance_margin) < ref_cost
                and self._is_contiguous_cheapest(k, horizon_end, t_c, t50, include_cv_break=True)
            ):
                return self._start(ADVANCE, t50, ref_cost, "advance",
                                   f"Vervroegen naar {t50:.0f} °C: warmte €{c_adv_eff:.3f}/kWh tegen €{ref_cost:.3f} voor {ref_label}")
        return DhwDecision(MODE_NORMAL, None, "daikin", f"Geen ingreep: warmte is nu niet duidelijk goedkoper dan voor {ref_label}")


# ---------------------------------------------------------------------------------------------
# Rollout over the horizon: the published DHW plan
# ---------------------------------------------------------------------------------------------

@dataclass
class DhwPolicyRun:
    start_idx: int
    end_idx: int                  # exclusive
    kind: str                     # preheat | advance | boost | boost_free | in_flight
    target_temp_c: float
    t_start_c: float
    t_end_c: float
    kwh_el: float
    cost_eur: float
    reason: str


@dataclass
class DhwPolicyResult:
    slot_modes: List[str]
    slot_targets: List[Optional[float]]
    slot_reasons: List[str]
    slot_dhw_kw: List[float]                  # expected DHW electric power (Open HEMS runs and Daikin's own runs)
    forced_slots: List[int]                   # SG4 quarters
    autonomous_slots: List[int]               # quarters in which the Daikin heats by itself (SG2)
    runs: List[DhwPolicyRun]
    trajectory: Dict[str, List[float]]        # temperatures_c, temperatures_p05_c, temperatures_p95_c, demand_kwh_th
    autonomous_trajectory: List[float]        # tank temperature without any intervention
    first_autonomous_start_idx: Optional[int]
    explanation: str
    total_kwh_el: float = 0.0
    total_cost_eur: float = 0.0
    autonomous_cost_eur: float = 0.0          # cost if Open HEMS only applied the peak lockouts
    saving_eur: float = 0.0                   # autonomous - plan, corrected for the heat left in the tank


def plan_dhw(
    slots: List[Any],
    t0_c: float,
    hard_slots: Set[int],
    dhw_model: Any,
    tariff_provider: Optional[TariffProvider] = None,
    spec: Optional[DhwTankSpec] = None,
    model_parameters: Optional[Dict[str, Any]] = None,
    params: Optional[DhwPolicyParams] = None,
    compressor_heating: bool = False,
    in_flight_target_c: Optional[float] = None,
    p05_factor: float = 0.25,
    p95_factor: float = 1.5,
    suppressed_forced_slots: Optional[Set[int]] = None,
    is_space_heating_enabled: bool = True,
) -> DhwPolicyResult:
    """
    Pure function: rolls the Daikin-first rules out over the horizon with the P50 tap profile,
    enforcing a mandatory rollout-verified net-savings gate on economic runs (BOOST / ADVANCE)
    so a loss-making boost can never be published or actuated.
    """
    spec = spec or DhwTankSpec()
    tp = tariff_provider or TariffProvider()
    inp = PolicyInputs.from_slots(
        slots, set(hard_slots), spec, dhw_model, tp, model_parameters,
        suppressed_forced_slots=suppressed_forced_slots,
        is_space_heating_enabled=is_space_heating_enabled,
    )
    n = inp.n

    # Counterfactual "Daikin autonomous" (SG1 in peaks only), same tank model and cost function
    auto_tank = DaikinTank(inp, t0_c, latch=compressor_heating)
    auto_cost = 0.0
    for k in range(n):
        kwh, _ = auto_tank.step(k, MODE_FORCED_OFF if k in inp.hard else MODE_NORMAL, None)
        if kwh > 0:
            auto_cost += calculate_slot_financials(inp.solar_kw[k], inp.unallocated_kw[k], kwh / DT_H, inp.price_all_in[k], DT_H, tp)[0]

    # Conservative terminal heat price: positive leftover heat valued at discounted min(mean, P25)
    pos_heat_price_per_k = 0.0
    neg_heat_price_per_k = 0.0
    if n:
        h_prices = [
            inp.p_eff[k] / dhw_cop(NORMAL_RUN_COP_TANK_C, inp.outdoor_temp_c[k], params=inp.model_parameters)
            for k in range(n)
        ]
        mean_hp = sum(h_prices) / n
        sorted_hp = sorted(h_prices)
        p25_hp = sorted_hp[len(sorted_hp) // 4]
        decay_6h = math.exp(-inp.ua_w_per_k * 6.0 / max(100.0, 1000.0 * inp.c_tank))
        pos_heat_price_per_k = inp.c_tank * min(mean_hp, p25_hp) * decay_6h
        neg_heat_price_per_k = inp.c_tank * mean_hp

    def _run_rollout(vetoed_starts: Set[int], with_bands: bool = True):
        policy = DhwPolicy(inp, params, vetoed_economic_starts=vetoed_starts)
        if in_flight_target_c is not None and t0_c < in_flight_target_c - policy.p.sg4_release_hysteresis_c:
            policy.start_in_flight(in_flight_target_c)

        tank = DaikinTank(inp, t0_c, latch=compressor_heating)
        band = (
            {f: DaikinTank(inp, t0_c, latch=compressor_heating, tap_factor=f) for f in (p05_factor, p95_factor)}
            if with_bands
            else {}
        )
        modes: List[str] = []
        targets: List[Optional[float]] = []
        reasons: List[str] = []
        dhw_kw: List[float] = []
        temps = [round(t0_c, 2)]
        t05 = [round(t0_c, 2)]
        t95 = [round(t0_c, 2)]
        autonomous: List[int] = []
        runs: List[DhwPolicyRun] = []
        open_run: Optional[Dict[str, Any]] = None
        total_kwh = 0.0
        total_cost = 0.0

        for k in range(n):
            d = policy.decide(k, tank.t_c, tank.latch)
            t_before = tank.t_c
            kwh, heating = tank.step(k, d.mode, d.target_temp_c)
            for b in band.values():
                b.step(k, d.mode, d.target_temp_c)
            cost = (
                calculate_slot_financials(inp.solar_kw[k], inp.unallocated_kw[k], kwh / DT_H, inp.price_all_in[k], DT_H, tp)[0]
                if kwh > 0
                else 0.0
            )
            total_kwh += kwh
            total_cost += cost
            modes.append(d.mode)
            targets.append(d.target_temp_c)
            reasons.append(d.reason)
            dhw_kw.append(round(kwh / DT_H, 3))
            temps.append(round(tank.t_c, 2))
            if with_bands:
                t05.append(round(band[p05_factor].t_c, 2))
                t95.append(round(band[p95_factor].t_c, 2))
            if heating and d.mode == MODE_NORMAL:
                autonomous.append(k)

            forced = d.mode in (MODE_FORCED_ON, MODE_MAX_ON)
            if forced and open_run is None:
                kind = policy.commit[0] if policy.commit else IN_FLIGHT
                open_run = {
                    "start": k, "kind": kind, "target": d.target_temp_c, "t_start": t_before,
                    "kwh": 0.0, "cost": 0.0, "reason": d.reason,
                }
            if open_run is not None and forced:
                open_run["kwh"] += kwh
                open_run["cost"] += cost
                open_run["target"] = d.target_temp_c
            if open_run is not None and (not forced or k == n - 1):
                end_i = k + 1 if forced else k
                run_tgt = float(open_run["target"]) if open_run["target"] is not None else spec.target_setpoint_c
                runs.append(DhwPolicyRun(
                    open_run["start"], end_i, open_run["kind"], run_tgt,
                    round(open_run["t_start"], 1), round(temps[end_i], 1), round(open_run["kwh"], 2),
                    round(open_run["cost"], 3), open_run["reason"],
                ))
                open_run = None

        cv_break_total = sum(
            policy.cv_break_cost_eur(r.start_idx)
            for r in runs
            if r.kind in (BOOST, ADVANCE)
        )
        dt_end = tank.t_c - auto_tank.t_c
        salvage = (dt_end * pos_heat_price_per_k) if dt_end >= 0.0 else (dt_end * neg_heat_price_per_k)
        net_saving = auto_cost - (total_cost + cv_break_total) + salvage
        return modes, targets, reasons, dhw_kw, temps, t05, t95, autonomous, runs, total_kwh, total_cost, net_saving

    # Rollout + mandatory net-savings gate for economic runs (BOOST / ADVANCE)
    # To test a run honestly (without it merely sliding 15 min later inside the same cheap valley),
    # we temporarily suppress the entire contiguous cheap window containing that run.
    vetoed: Set[int] = set()
    roll = _run_rollout(vetoed, with_bands=False)
    for _ in range(6):
        cur_runs = roll[8]
        cur_saving = roll[11]
        econ_runs = [r for r in cur_runs if r.kind in (BOOST, ADVANCE)]
        if not econ_runs:
            break
        vetoed_any = False
        for r in econ_runs:
            # Expand veto across the run's cheap price plateau so the counterfactual truly skips this run
            p_start = inp.p_eff[r.start_idx]
            w_end = r.end_idx
            while w_end < n and inp.p_eff[w_end] <= p_start + 0.02:
                w_end += 1
            window_slots = set(range(r.start_idx, max(r.end_idx, w_end)))
            alt_vetoed = vetoed | window_slots
            alt_roll = _run_rollout(alt_vetoed, with_bands=False)
            alt_saving = alt_roll[11]
            # Keep economic run ONLY if its marginal net saving over removing it >= €0.05
            if (cur_saving - alt_saving) < DhwPolicy.MIN_ECONOMIC_RUN_SAVING_EUR:
                vetoed = alt_vetoed
                roll = alt_roll
                vetoed_any = True
                break
        if not vetoed_any:
            break

    # Final rollout with full P05/P95 uncertainty bands
    modes, targets, reasons, dhw_kw, temps, t05, t95, autonomous, runs, total_kwh, total_cost, saving = _run_rollout(
        vetoed, with_bands=True
    )

    auto_temps, auto_heat = forecast_autonomous(inp, 0, t0_c, compressor_heating, n)
    first_auto = next((j for j, h in enumerate(auto_heat) if h), None)
    def when(k: int) -> str:
        """Clock time of quarter k, prefixed with the day when it is not the first day of the horizon."""
        day0 = (inp.dts[0].astimezone(AMS_TZ) if inp.dts[0].tzinfo else inp.dts[0]).date()
        dk = inp.dts[k].astimezone(AMS_TZ) if inp.dts[k].tzinfo else inp.dts[k]
        offset = (dk.date() - day0).days
        prefix = {0: "", 1: "morgen "}.get(offset, f"over {offset} dagen ")
        return prefix + dk.strftime("%H:%M")

    if runs:
        explanation = " ".join(f"{when(r.start_idx)}: {r.reason}." for r in runs[:3])
    elif first_auto is not None:
        explanation = f"Geen ingreep nodig: de Daikin warmt zelf op rond {when(first_auto)}."
    else:
        explanation = "Geen ingreep nodig: het vat blijft binnen de horizon boven de comfortgrens."

    return DhwPolicyResult(
        slot_modes=modes, slot_targets=targets, slot_reasons=reasons, slot_dhw_kw=dhw_kw,
        forced_slots=[k for k, m in enumerate(modes) if m in (MODE_FORCED_ON, MODE_MAX_ON)],
        autonomous_slots=autonomous, runs=runs,
        trajectory={"temperatures_c": temps, "temperatures_p05_c": t05, "temperatures_p95_c": t95,
                    "demand_kwh_th": [round(q, 4) for q in inp.tap_p50_kwh]},
        autonomous_trajectory=[round(t, 2) for t in auto_temps], first_autonomous_start_idx=first_auto,
        explanation=explanation, total_kwh_el=round(total_kwh, 2), total_cost_eur=round(total_cost, 3),
        autonomous_cost_eur=round(auto_cost, 3), saving_eur=round(saving, 3),
    )
