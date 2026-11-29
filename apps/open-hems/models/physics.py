"""
Open HEMS Core Physics & Thermodynamic Engine
=============================================
Pure, stateless mathematical and physical functions for thermodynamic modeling.
Belongs to the Core Layer 0 contract layer (models/) — accessible by all layers (1-5)
without violating unidirectional architecture (Laag 1 -> 2 -> 3 -> 4/5).
"""

from typing import Optional, Any, Tuple


def calculate_carnot_cop(
    outdoor_temp_c: float,
    flow_temp_c: float = 35.0,
    carnot_efficiency: float = 0.48,
    defrost_min_temp_c: float = -2.0,
    defrost_max_temp_c: float = 4.0,
    defrost_penalty: float = 0.85,
    min_cop: float = 2.2,
    max_cop: float = 6.8
) -> float:
    """
    Calculates temperature-dependent Carnot COP with empirical heat pump scaling.

    Formula:
        COP_Carnot = T_flow_k / max(8.0, T_flow_k - T_source_k)
        COP_empirical = carnot_efficiency * COP_Carnot

    Includes defrost cycle penalty near freezing (-2°C to +4°C).
    Bounds: [min_cop, max_cop] (default [2.2, 6.8]).
    """
    t_flow_k = flow_temp_c + 273.15
    t_source_k = outdoor_temp_c + 273.15
    delta_t = max(8.0, t_flow_k - t_source_k)
    theoretical_cop = t_flow_k / delta_t
    cop = carnot_efficiency * theoretical_cop

    # Defrost penalty near freezing (-2°C to +4°C)
    if defrost_min_temp_c <= outdoor_temp_c <= defrost_max_temp_c:
        cop *= defrost_penalty

    return round(max(min_cop, min(max_cop, cop)), 2)


# Measured seasonal CV COP per outdoor temperature (net heat / electricity, defrost included).
# Single Source of Truth shared by Layer 2 calibration (learned_forecaster) and Layer 3 planning (space_heating_policy).
MEASURED_CV_COP_CURVE = ((-2.0, 2.42), (2.0, 2.64), (6.0, 3.56), (10.0, 4.52), (14.0, 5.48))
MEASURED_CV_COP_BOUNDS = (1.8, 6.0)


def calculate_measured_cv_cop(
    outdoor_temp_c: float,
    curve: Tuple[Tuple[float, float], ...] = MEASURED_CV_COP_CURVE,
    bounds: Tuple[float, float] = MEASURED_CV_COP_BOUNDS,
) -> float:
    """
    Measured heat-pump COP for space heating at this outdoor temperature (piecewise linear interpolation,
    extrapolated linearly outside the curve endpoints and clamped to bounds).
    """
    pts = curve
    t = float(outdoor_temp_c)
    if t <= pts[0][0]:
        (t0, c0), (t1, c1) = pts[0], pts[1]
    elif t >= pts[-1][0]:
        (t0, c0), (t1, c1) = pts[-2], pts[-1]
    else:
        k = next(i for i in range(len(pts) - 1) if pts[i][0] <= t <= pts[i + 1][0])
        (t0, c0), (t1, c1) = pts[k], pts[k + 1]
    cop = c0 + (c1 - c0) * (t - t0) / (t1 - t0)
    lo, hi = bounds
    return round(max(lo, min(hi, cop)), 2)


# Shared CV cold-start, defrost & LWT boost physics (Layer 0 SOT shared by
# lockout_economics, space_heating_policy, and dhw_policy).
STARTUP_SURGE_LOSS_FRACTION: float = 0.35      # Fraction of startup surge electricity lost to elevated LWT / ramp COP drop
HYDRONIC_LOOP_REHEAT_KWH_TH: float = 0.25      # Pipe/buffer/HX standby cooling loss per full compressor stop
COLD_START_DEFROST_START_C: float = 4.0        # Onset of cold-start frosting ramp (°C)
COLD_START_DEFROST_FULL_C: float = 1.0         # Full cold-start defrost penalty temperature (°C)
COLD_START_DEFROST_MIN_KWH: float = 0.35       # Full extra electrical kWh lost to cold-start defrost + reverse extraction
LWT_COP_SENSITIVITY_PER_K_ROOM: float = 0.09   # ~9% COP penalty per +1 K room boost (~+4 K LWT lift)


def cv_cold_start_defrost_kwh(t_out_c: float, defrost_extra_kwh: float = 0.23) -> float:
    """Smooth physical ramp: 0 kWh at >= 4.0 °C -> max(0.35, 1.5 * defrost_extra_kwh) at <= 1.0 °C."""
    t = float(t_out_c)
    if t >= COLD_START_DEFROST_START_C:
        return 0.0
    span = COLD_START_DEFROST_START_C - COLD_START_DEFROST_FULL_C
    frac = min(1.0, max(0.0, (COLD_START_DEFROST_START_C - t) / span))
    return frac * max(COLD_START_DEFROST_MIN_KWH, 1.5 * max(0.0, float(defrost_extra_kwh)))


def cv_cold_start_waste_kwh(
    t_out_c: float,
    startup_surge_extra_kwh: float,
    cop_cv: float,
    defrost_extra_kwh: float = 0.23,
) -> float:
    """Total non-useful electrical energy (kWh_el) wasted by breaking continuous CV modulation."""
    return (
        STARTUP_SURGE_LOSS_FRACTION * max(0.0, float(startup_surge_extra_kwh))
        + (HYDRONIC_LOOP_REHEAT_KWH_TH / max(1.0, float(cop_cv)))
        + cv_cold_start_defrost_kwh(t_out_c, defrost_extra_kwh=defrost_extra_kwh)
    )


def calculate_cv_effective_cop(
    outdoor_temp_c: float,
    room_boost_k: float = 0.0,
    curve: Tuple[Tuple[float, float], ...] = MEASURED_CV_COP_CURVE,
    bounds: Tuple[float, float] = MEASURED_CV_COP_BOUNDS,
) -> float:
    """Measured CV COP adjusted smoothly for LWT lift required during SG3 room buffering."""
    base_cop = calculate_measured_cv_cop(outdoor_temp_c, curve=curve, bounds=bounds)
    boost = max(0.0, float(room_boost_k))
    if boost <= 1e-6:
        return base_cop
    return round(max(1.5, base_cop / (1.0 + LWT_COP_SENSITIVITY_PER_K_ROOM * boost)), 2)


_LOGGED_COP_FALLBACK = False
_LOGGED_POWER_FALLBACK = False


def get_dhw_cop_params(params: Optional[dict] = None) -> tuple:
    """Extracts DHW COP parameters from params dict with canonical defaults."""
    global _LOGGED_COP_FALLBACK
    p = params or {}
    has_custom = False
    if "dhw_cop" in p and isinstance(p["dhw_cop"], dict):
        cop_cfg = p["dhw_cop"]
        has_custom = True
    elif "dhw_tank" in p and isinstance(p["dhw_tank"], dict) and "cop_50" in p["dhw_tank"]:
        cop_cfg = p["dhw_tank"]
        has_custom = True
    else:
        cop_cfg = {}
        if not _LOGGED_COP_FALLBACK:
            print("[WARN] get_dhw_cop_params: geen 'dhw_cop' blok in modelparameters; teruggevallen op standaarden (cop_50=2.0).")
            _LOGGED_COP_FALLBACK = True

    cop_50 = float(cop_cfg.get("cop_50") or cop_cfg.get("COP_50") or 2.0)
    k_t = float(cop_cfg.get("k_t") or cop_cfg.get("k_T") or 0.07)
    k_out = float(cop_cfg.get("k_out") or cop_cfg.get("k_OUT") or 0.05)
    cop_min = float(cop_cfg.get("cop_min") or cop_cfg.get("COP_min") or 1.4)
    cop_max = float(cop_cfg.get("cop_max") or cop_cfg.get("COP_max") or 3.2)
    return cop_50, k_t, k_out, cop_min, cop_max


def load_dhw_cop_params(path: Optional[Any] = None) -> dict:
    """Loads dhw_cop configuration dictionary from model parameter file or canonical defaults."""
    import json
    from pathlib import Path
    default_paths = [
        Path(path) if path else None,
        Path("/config/heatpump_model_parameters.json"),
        Path(__file__).parent.parent / "data" / "heatpump_model_parameters.json"
    ]
    for p in default_paths:
        if p and p.exists():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if "dhw_cop" in data and isinstance(data["dhw_cop"], dict):
                        return data["dhw_cop"]
                    elif "dhw_tank" in data and isinstance(data["dhw_tank"], dict):
                        return data["dhw_tank"]
            except Exception:
                pass
    return {
        "cop_50": 2.0,
        "k_t": 0.07,
        "k_out": 0.05,
        "cop_min": 1.4,
        "cop_max": 3.2
    }


def get_dhw_power_params(params: Optional[dict] = None) -> Tuple[float, float, float, float, float]:
    """
    Returns (p_50, k_t_tank, k_out, p_min, p_max).
    Default calibration from 60-day InfluxDB empirical data:
        P_el(50C, 10C out) = 2.72 kW
        k_t_tank = 0.074 kW / K
        k_out = 0.057 kW / K
        clamp = [1.6 kW, 3.5 kW]
    """
    if params and isinstance(params, dict):
        p_cfg = params.get("dhw_power")
        if isinstance(p_cfg, dict):
            return (
                float(p_cfg.get("p_nom_50", 2.72)),
                float(p_cfg.get("k_t_tank", 0.074)),
                float(p_cfg.get("k_out", 0.057)),
                float(p_cfg.get("p_min_kw", 1.6)),
                float(p_cfg.get("p_max_kw", 3.5)),
            )
    global _LOGGED_POWER_FALLBACK
    if not _LOGGED_POWER_FALLBACK:
        print("[WARN] get_dhw_power_params: geen 'dhw_power' blok in modelparameters; teruggevallen op standaarden (p_nom_50=2.72).")
        _LOGGED_POWER_FALLBACK = True
    return (2.72, 0.074, 0.057, 1.6, 3.5)


def dhw_electric_power_kw(
    t_tank_c: float,
    t_outdoor_c: Optional[float] = None,
    params: Optional[dict] = None
) -> float:
    """
    Pure function: empirical tank-temperature and outdoor-temperature-dependent DHW electrical power (kW).
    Formula:
        dhw_electric_power_kw(t_tank_c, t_outdoor_c, params) = clamp(
            P_50 + k_t_tank * (t_tank_c - 50.0) - k_out * (t_outdoor_c - 10.0),
            P_min,
            P_max
        )
    """
    p_50, k_t_tank, k_out, p_min, p_max = get_dhw_power_params(params)
    t_out = 10.0 if t_outdoor_c is None else float(t_outdoor_c)
    raw_p = p_50 + (k_t_tank * (float(t_tank_c) - 50.0)) - (k_out * (t_out - 10.0))
    clamped = max(p_min, min(p_max, raw_p))
    return round(clamped, 3)


def dhw_cop(
    t_tank_c: float,
    t_outdoor_c: Optional[float] = None,
    params: Optional[dict] = None
) -> float:
    """
    Pure function: empirical tank-temperature and outdoor-temperature-dependent DHW COP.
    Formula:
        dhw_cop(t_tank_c, t_outdoor_c, params) = clamp(
            COP_50 - k_T * (t_tank_c - 50.0) + k_out * (t_outdoor_c - 10.0),
            COP_min,
            COP_max
        )
    Baseline start values:
        COP_50 = 2.85
        k_T = 0.07 per K (yields 2.15 at 60°C)
        k_out = 0.05 per K
        clamp: [1.6, 3.6]
    All five values come from params dict (e.g. heatpump_model_parameters.json).
    If t_outdoor_c is None, nominal 10.0°C reference condition is assumed.
    """
    cop_50, k_t, k_out, cop_min, cop_max = get_dhw_cop_params(params)
    t_out = 10.0 if t_outdoor_c is None else float(t_outdoor_c)
    raw_cop = cop_50 - (k_t * (float(t_tank_c) - 50.0)) + (k_out * (t_out - 10.0))
    clamped = max(cop_min, min(cop_max, raw_cop))
    return round(clamped, 4)


def dhw_heat_delivered_kwh(
    t_tank_c: float,
    t_outdoor_c: Optional[float],
    p_el_kw: float,
    dt_h: float = 0.25,
    params: Optional[dict] = None
) -> float:
    """
    Pure function: Delivered thermal energy (kWh_th) during time window dt_h.
    q_geleverd = p_el_kw * dhw_cop(t_tank_c, t_outdoor_c, params) * dt_h
    """
    cop = dhw_cop(t_tank_c, t_outdoor_c, params=params)
    return p_el_kw * cop * dt_h


def dhw_step(
    t_tank_c: float,
    u: float,
    q_tap_kwh: float,
    t_outdoor_c: Optional[float] = None,
    dt_h: float = 0.25,
    spec: Any = None,
    params: Optional[dict] = None,
    t_max_c: Optional[float] = None,
    t_amb_c: float = 18.0,
) -> float:
    """
    Pure function: 1D lumped-capacitance DHW tank energy balance step.
    t_next = t + ( u * q_geleverd - UA * (t - T_amb) * dt_h / 1000 - q_tap_kwh ) / C
    Bounded on [15.0, T_max]; above T_max no heat is added.
    """
    # 1. Thermal capacity C (kWh / K)
    c_tank = 0.407
    if spec is not None:
        if hasattr(spec, "thermal_capacity_kwh_per_k"):
            c_tank = float(spec.thermal_capacity_kwh_per_k)
        elif isinstance(spec, dict) and "thermal_capacity_kwh_per_k" in spec:
            c_tank = float(spec["thermal_capacity_kwh_per_k"])
        elif hasattr(spec, "c_tank_kwh_per_c"):
            c_tank = float(spec.c_tank_kwh_per_c)

    # 2. Standby loss UA (W / K)
    ua = 2.5
    if spec is not None:
        if hasattr(spec, "ua_w_per_k") and getattr(spec, "ua_w_per_k") is not None:
            ua = float(spec.ua_w_per_k)
        elif hasattr(spec, "standby_loss_w_per_k") and getattr(spec, "standby_loss_w_per_k") is not None:
            ua = float(spec.standby_loss_w_per_k)
        elif isinstance(spec, dict):
            if "ua_w_per_k" in spec:
                ua = float(spec["ua_w_per_k"])
            elif "standby_loss_w_per_k" in spec:
                ua = float(spec["standby_loss_w_per_k"])
    elif params is not None:
        p_tank = params.get("dhw_tank", {})
        if isinstance(p_tank, dict) and "standby_loss_w_per_k" in p_tank:
            ua = float(p_tank["standby_loss_w_per_k"])
        elif "standby_loss_w_per_k" in params:
            ua = float(params["standby_loss_w_per_k"])

    # 3. Cutoff / maximum temperature T_max (°C)
    t_max = 60.0
    if t_max_c is not None:
        t_max = float(t_max_c)
    elif spec is not None:
        if hasattr(spec, "target_temp_c") and getattr(spec, "target_temp_c") is not None:
            t_max = float(spec.target_temp_c)
        elif hasattr(spec, "boost_setpoint_c") and getattr(spec, "boost_setpoint_c") is not None:
            t_max = float(spec.boost_setpoint_c)
        elif hasattr(spec, "target_setpoint_c") and getattr(spec, "target_setpoint_c") is not None:
            t_max = float(spec.target_setpoint_c)
        elif hasattr(spec, "t_max_c") and getattr(spec, "t_max_c") is not None:
            t_max = float(spec.t_max_c)
        elif isinstance(spec, dict):
            if "target_temp_c" in spec:
                t_max = float(spec["target_temp_c"])
            elif "t_max_c" in spec:
                t_max = float(spec["t_max_c"])

    # 4. Compressor electric power P_el (kW)
    p_el_kw = dhw_electric_power_kw(t_tank_c, t_outdoor_c, params=params)
    if spec is not None and not isinstance(spec, dict):
        if hasattr(spec, "get_electric_power_kw"):
            try:
                p_el_kw = float(getattr(spec, "get_electric_power_kw")(t_tank_c, outdoor_temp_c=t_outdoor_c, params=params))
            except TypeError:
                p_el_kw = float(getattr(spec, "get_electric_power_kw")(t_tank_c))
        elif hasattr(spec, "heat_pump_power_kw") and getattr(spec, "heat_pump_power_kw") is not None:
            p_el_kw = float(spec.heat_pump_power_kw)
        elif hasattr(spec, "heat_pump_electric_kw") and getattr(spec, "heat_pump_electric_kw") is not None:
            p_el_kw = float(spec.heat_pump_electric_kw)
            if t_tank_c > 52.0 and hasattr(spec, "solar_boost_electric_kw"):
                p_el_kw = float(spec.solar_boost_electric_kw)
    elif isinstance(spec, dict):
        p_el_kw = float(spec.get("heat_pump_power_kw") or spec.get("heat_pump_electric_kw") or p_el_kw)

    # 5. Delivered heat q_geleverd
    # Above T_max no heat is added; heat addition cannot exceed T_max
    if u > 0 and t_tank_c < t_max:
        raw_heat = dhw_heat_delivered_kwh(t_tank_c, t_outdoor_c, p_el_kw, dt_h, params)
        max_heat_possible = max(0.0, (t_max - t_tank_c) * c_tank)
        q_delivered = min(u * raw_heat, max_heat_possible)
    else:
        q_delivered = 0.0

    # 6. Standby heat loss
    q_standby = (ua * max(0.0, t_tank_c - t_amb_c) * dt_h) / 1000.0

    # 7. Energy balance & bounding
    t_next_raw = t_tank_c + (q_delivered - q_standby - float(q_tap_kwh)) / c_tank
    max_bound = max(t_tank_c, t_max)
    t_next = max(15.0, min(max_bound, t_next_raw))
    return t_next


def calculate_dhw_cop(
    target_temp_c: float,
    outdoor_temp_c: Optional[float] = None,
    min_cop: float = 1.4,
    max_cop: float = 3.2,
    params: Optional[dict] = None,
) -> float:
    """
    Thin wrapper around canonical dhw_cop for backward compatibility with existing callers.
    """
    cop = dhw_cop(
        t_tank_c=target_temp_c,
        t_outdoor_c=outdoor_temp_c,
        params=params,
    )
    return round(max(min_cop, min(max_cop, cop)), 2)


def calculate_dhw_thermal_output_kw(
    target_temp_c: float,
    heat_pump_electric_kw: float = 3.0,
    solar_boost_electric_kw: float = 3.0,
    outdoor_temp_c: Optional[float] = None,
    params: Optional[dict] = None,
) -> float:
    """
    Thermodynamically consistent thermal output (kW_th) delivered by heat pump for DHW heating.
    P_th = P_el * dhw_cop(target, outdoor_temp_c).
    """
    p_el = solar_boost_electric_kw if target_temp_c > 52.0 else heat_pump_electric_kw
    cop = dhw_cop(t_tank_c=target_temp_c, t_outdoor_c=outdoor_temp_c, params=params)
    return round(p_el * cop, 3)
