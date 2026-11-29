"""
Open HEMS: Heating Gatekeeper
=============================
Pre-Flight poortwachter voor Ruimteverwarming (CV Vloerbuffer).
Bewaakt hydraulische scheiding tijdens DHW, betonbuffer pre-heating en lockout-horizon.
"""

from typing import Optional
from layer4_control.preflight.models import GatekeeperDecision, SubsystemLiveState, LockoutHorizon


class HeatingGatekeeper:
    """Pre-Flight poortwachter voor Ruimteverwarming (CV Vloerbuffer)."""

    DEFAULT_PREHEAT_DELTA_C = 1.0
    DEFAULT_PREHEAT_LEAD_MINS = 90.0
    DEFAULT_MIN_CV_RUN_MINS = 30.0
    DEFAULT_MIN_PREHEAT_LEAD_MINS = 40.0

    def __init__(
        self,
        preheat_delta_c: float = DEFAULT_PREHEAT_DELTA_C,
        preheat_lead_mins: float = DEFAULT_PREHEAT_LEAD_MINS,
        min_cv_run_mins: float = DEFAULT_MIN_CV_RUN_MINS,
        min_preheat_lead_mins: float = DEFAULT_MIN_PREHEAT_LEAD_MINS,
    ):
        self.preheat_delta_c = preheat_delta_c
        self.preheat_lead_mins = preheat_lead_mins
        self.min_cv_run_mins = min_cv_run_mins
        self.min_preheat_lead_mins = min_preheat_lead_mins

    def evaluate(
        self,
        state: SubsystemLiveState,
        horizon: Optional[LockoutHorizon] = None,
        is_dhw_running: bool = False,
        is_heating_active: bool = False,
        planned_mode: str = "normal",
    ) -> GatekeeperDecision:
        # 1. Hydraulische isolatie: CV MOET UIT als boiler draait (blokkeert 9kW BUH)
        if is_dhw_running:
            return GatekeeperDecision(
                action="ISOLATE",
                reason="Hydraulische uitsluiting: CV-schakelaar geforceerd UIT ter bescherming tegen 9 kW back-up heater tijdens tapwater.",
                target_mode="off"
            )

        # 1b. Pure hardware guardrail: CV uitgeschakeld -> geen SG3 vloerbuffer sturen
        if not state.is_space_heating_enabled:
            if planned_mode == "advised_on":
                return GatekeeperDecision(
                    action="DEFER",
                    reason="Ruimteverwarming (CV) is uitgeschakeld; geplande SG3 vloerbuffer onderdrukt.",
                    target_mode="normal",
                    metrics={"is_space_heating_enabled": False},
                )
            return GatekeeperDecision(action="NORMAL", reason="CV uitgeschakeld.", target_mode="normal")

        # 1c. Daikin [1.9.1] SG3-plafond bewaken (voorkomt 33W idle SG3 hold boven comfortsetpoint)
        if planned_mode == "advised_on":
            sg3_ceil = float(state.sg3_comfort_setpoint_c)
            if state.room_temp_c >= sg3_ceil - 0.1:
                return GatekeeperDecision(
                    action="IDLE",
                    reason=f"Kamertemperatuur ({state.room_temp_c:.1f}°C) zit al op/boven Daikin [1.9.1] SG3-plafond ({sg3_ceil:.1f}°C); SG3 overgeslagen.",
                    target_mode="normal",
                    metrics={"room_temp_c": state.room_temp_c, "sg3_comfort_setpoint_c": sg3_ceil},
                )
            if state.minutes_until_forced_dhw is not None and 0.0 <= state.minutes_until_forced_dhw < 30.0:
                return GatekeeperDecision(
                    action="DEFER",
                    reason=f"Geplande SG4 tapwaterrun start over {state.minutes_until_forced_dhw:.0f}m (< 30m); SG3 vloerbuffer uitgesteld om koude CV-onderbreking te voorkomen.",
                    target_mode="normal",
                    metrics={"minutes_until_forced_dhw": state.minutes_until_forced_dhw},
                )

        # 2. Lockout-horizon checks (pure hardware guardrails; Layer 3 SpaceHeatingPolicy owns SG3 PREHEAT)
        if horizon and horizon.minutes_until_lockout is not None:
            mins_left = horizon.minutes_until_lockout

            # A. Te dicht op de spits voor een nieuwe run: voorkom inefficiënte korte run van < 30 min
            if not is_heating_active and 0 < mins_left < self.min_cv_run_mins:
                min_comfort = state.room_setpoint_c - 0.5
                if state.room_temp_c >= min_comfort:
                    return GatekeeperDecision(
                        action="DEFER",
                        reason=f"Spitsblok start over {mins_left:.0f}m (< {self.min_cv_run_mins:.0f}m minimum runduur). "
                               f"Kamer ({state.room_temp_c:.1f}°C) comfortabel genoeg (>= {min_comfort:.1f}°C); run uitgesteld tot na de spits.",
                        target_mode="normal",
                        metrics={"minutes_until_lockout": mins_left, "min_cv_run_mins": self.min_cv_run_mins}
                    )

            # B. Geadviseerd uit respecteren & nuanceren:
            if horizon.is_currently_advised_off:
                if is_heating_active:
                    return GatekeeperDecision(
                        action="CONTINUE_RUN",
                        reason="Lopende stookrun gedetecteerd tijdens geadviseerd uit (P75 piekschouder); "
                               "mag gemoduleerd doorlopen in stand auto om koude herstartverliezen te voorkomen.",
                        target_mode="normal",
                        metrics={"is_heating_active": True, "is_advised_off": True}
                    )
                else:
                    min_comfort = state.room_setpoint_c - 0.5
                    if state.room_temp_c >= min_comfort:
                        return GatekeeperDecision(
                            action="DEFER",
                            reason=f"Geadviseerd uit (P75 piekschouder) actief en pomp staat stil. "
                                   f"Nieuwe koude start geweerd (kamer {state.room_temp_c:.1f}°C >= {min_comfort:.1f}°C) om startverliezen bij verhoogd tarief te voorkomen.",
                            target_mode="normal",
                            metrics={"is_heating_active": False, "is_advised_off": True}
                        )

        return GatekeeperDecision(action="NORMAL", reason="Normaal stooklijnbedrijf.", target_mode="normal")
