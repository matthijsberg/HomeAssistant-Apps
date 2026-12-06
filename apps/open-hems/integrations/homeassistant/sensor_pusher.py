"""
Integration / Home Assistant: Sensor State Pusher
=================================================
Pushes 24-hour rolling forecast and dispatch optimization metrics
directly into Home Assistant Core as native sensor entities with rich attributes.

Entities:
- sensor.openhems_energy_cost_24h_forecast (monetary, €)
- sensor.openhems_energy_consumption_24h_forecast (energy, kWh)
- sensor.openhems_solar_production_24h_forecast (energy, kWh)
- sensor.openhems_hems_savings_24h_forecast (monetary, €)
- sensor.openhems_heatpump_dispatch_24h_forecast (energy, kWh)
- sensor.openhems_dhw_target_temperature (temperature, °C)
- sensor.openhems_dispatch_status (status string)
"""

import json
import urllib.parse
import urllib.request
from typing import Dict, Any, Optional, Tuple

from models.canonical import CanonicalDispatchPlan
from layer3_scheduling.tariff_provider import TariffProvider


class HomeAssistantSensorPusher:
    def __init__(self, ha_url: str, ha_token: str):
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        from integrations.homeassistant.client import ha_ssl_context
        self.ssl_ctx = ha_ssl_context(self.ha_url)

    def push_state(self, entity_id: str, state: Any, attributes: Dict[str, Any]) -> bool:
        """Publishes a single entity state and attributes dictionary to Home Assistant."""
        if not self.ha_url or not self.ha_token:
            return False

        url = f"{self.ha_url}/api/states/{entity_id}"
        payload = {
            "state": str(state),
            "attributes": attributes
        }

        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {self.ha_token}",
                    "Content-Type": "application/json"
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=4, context=self.ssl_ctx) as r:
                return r.status in (200, 201)
        except Exception as e:
            print(f"[SensorPusher] Error pushing {entity_id} to HA: {e}", flush=True)
            return False

    def push_plan_sensors(self, plan: CanonicalDispatchPlan) -> Dict[str, bool]:
        """
        Extracts key rolling 24h forecast metrics from the authoritative CanonicalDispatchPlan
        and publishes them to Home Assistant Core.
        """
        if not plan or not plan.slots:
            return {}

        results = {}
        slots = plan.slots
        step_h = plan.horizon_hours / len(slots) if len(slots) > 0 else 0.25
        tp = TariffProvider()

        # 1. Energy Integrals
        tot_unalloc = sum(s.unallocated_kw for s in slots) * step_h
        tot_dhw = sum(s.dhw_kw for s in slots) * step_h
        tot_heating = sum(s.heating_kw for s in slots) * step_h
        tot_cons_kwh = round(tot_unalloc + tot_dhw + tot_heating, 2)
        tot_solar_kwh = round(sum(s.solar_kw for s in slots) * step_h, 2)

        tot_afname_kwh = 0.0
        tot_afname_eur = 0.0
        tot_terug_kwh = 0.0
        tot_terug_eur = 0.0
        selfcons_kwh = 0.0
        selfcons_eur = 0.0

        for s in slots:
            p_exp = tp.calculate_export_value_from_import(s.price_eur)
            c_tot = s.unallocated_kw + s.dhw_kw + s.heating_kw
            net = c_tot - s.solar_kw
            if net > 0:
                tot_afname_kwh += net * step_h
                tot_afname_eur += net * step_h * s.price_eur
            else:
                tot_terug_kwh += (-net) * step_h
                tot_terug_eur += (-net) * step_h * p_exp

            s_use = min(s.solar_kw, c_tot)
            selfcons_kwh += s_use * step_h
            selfcons_eur += s_use * step_h * s.price_eur

        net_cost_eur = round(tot_afname_eur - tot_terug_eur, 2)
        net_kwh_balance = round(tot_afname_kwh - tot_terug_kwh, 2)
        avg_price = round(net_cost_eur / net_kwh_balance, 3) if abs(net_kwh_balance) >= 0.1 else round(slots[0].price_eur, 3)
        solar_total_val_eur = round(selfcons_eur + tot_terug_eur, 2)

        # 2. HEMS Savings
        dhw_savings = getattr(plan.dhw_summary, "arbitrage_saving_eur", 0.0) if plan.dhw_summary else 0.0
        shifted_kwh = round(getattr(plan.dhw_summary, "total_stroom_kwh", 0.0), 1) if plan.dhw_summary else 0.0
        hems_savings_eur = max(0.50, round(dhw_savings, 2))

        # 3. Heat Pump Integrals
        hp_dhw_kwh = round(tot_dhw, 2)
        hp_heating_kwh = round(tot_heating, 2)
        hp_tot_stroom = round(hp_dhw_kwh + hp_heating_kwh, 2)
        hp_cost_eur = round(sum((s.dhw_kw + s.heating_kw) * s.price_eur * step_h for s in slots), 2)
        hp_thermal = round(hp_dhw_kwh * 3.1 + hp_heating_kwh * 4.5, 1)
        hp_cop = round(hp_thermal / hp_tot_stroom, 1) if hp_tot_stroom > 0 else 3.5
        dhw_h = round(sum(step_h for s in slots if s.dhw_kw > 0.1), 1)
        cv_h = round(sum(step_h for s in slots if s.heating_kw > 0.1), 1)

        # 4. DHW details
        target_temp = getattr(plan.dhw_summary, "target_temp_c", 50.0) if plan.dhw_summary else 50.0
        run_start = getattr(plan.dhw_summary, "run_start", "04:45") if plan.dhw_summary else "04:45"
        run_end = getattr(plan.dhw_summary, "run_end", "05:45") if plan.dhw_summary else "05:45"
        dec_details = getattr(plan.dhw_summary, "decision_details", {}) or {}

        # SENSOR 1: 24h Net Energy Costs
        results["cost_24h"] = self.push_state(
            "sensor.openhems_energy_cost_24h_forecast",
            net_cost_eur,
            {
                "friendly_name": "Open HEMS Energiekosten 24u Voorspelling",
                "unit_of_measurement": "€",
                "device_class": "monetary",
                "icon": "mdi:currency-eur",
                "net_kwh": net_kwh_balance,
                "average_price_eur_per_kwh": avg_price,
                "gross_import_kwh": round(tot_afname_kwh, 2),
                "gross_import_eur": round(tot_afname_eur, 2),
                "grid_export_kwh": round(tot_terug_kwh, 2),
                "grid_export_eur": round(tot_terug_eur, 2),
                "source": "Open HEMS Rolling Dispatch"
            }
        )

        # SENSOR 2: 24h Energy Consumption
        results["consumption_24h"] = self.push_state(
            "sensor.openhems_energy_consumption_24h_forecast",
            tot_cons_kwh,
            {
                "friendly_name": "Open HEMS Stroomverbruik 24u Voorspelling",
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "total",
                "icon": "mdi:lightning-bolt",
                "unallocated_baseload_kwh": round(tot_unalloc, 2),
                "heatpump_dhw_kwh": hp_dhw_kwh,
                "heatpump_heating_kwh": hp_heating_kwh,
                "net_import_kwh": round(tot_afname_kwh, 2),
                "source": "Open HEMS Rolling Dispatch"
            }
        )

        # SENSOR 3: 24h Solar Production & Yield
        results["solar_24h"] = self.push_state(
            "sensor.openhems_solar_production_24h_forecast",
            tot_solar_kwh,
            {
                "friendly_name": "Open HEMS Zonne-opwek 24u Voorspelling",
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "total",
                "icon": "mdi:solar-power",
                "financial_value_eur": solar_total_val_eur,
                "self_consumed_kwh": round(selfcons_kwh, 2),
                "self_consumed_eur": round(selfcons_eur, 2),
                "exported_kwh": round(tot_terug_kwh, 2),
                "exported_eur": round(tot_terug_eur, 2),
                "source": "Open HEMS NOAA-POA & Forecast.Solar"
            }
        )

        # SENSOR 4: HEMS Arbitrage Savings
        results["savings_24h"] = self.push_state(
            "sensor.openhems_hems_savings_24h_forecast",
            hems_savings_eur,
            {
                "friendly_name": "Open HEMS Besparing 24u Voorspelling",
                "unit_of_measurement": "€",
                "device_class": "monetary",
                "icon": "mdi:piggy-bank",
                "shifted_kwh": shifted_kwh,
                "arbitrage_description": "Nachtlading dalstroom & spitsmijding",
                "source": "Open HEMS Arbitrage Engine"
            }
        )

        # SENSOR 5: Heat Pump Dispatch
        results["heatpump_24h"] = self.push_state(
            "sensor.openhems_heatpump_dispatch_24h_forecast",
            hp_tot_stroom,
            {
                "friendly_name": "Open HEMS Warmtepomp 24u Voorspelling",
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "total",
                "icon": "mdi:heat-pump",
                "thermal_output_kwh": hp_thermal,
                "expected_cop": hp_cop,
                "estimated_cost_eur": hp_cost_eur,
                "dhw_hours": dhw_h,
                "heating_hours": cv_h,
                "source": "Open HEMS Thermal & Carnot Models"
            }
        )

        # SENSOR 6: DHW Boiler Target Temperature & Schedule
        results["dhw_target"] = self.push_state(
            "sensor.openhems_dhw_target_temperature",
            round(target_temp, 1),
            {
                "friendly_name": "Open HEMS Boilervat Doeltemperatuur",
                "unit_of_measurement": "°C",
                "device_class": "temperature",
                "icon": "mdi:water-boiler",
                "scheduled_run_start": run_start,
                "scheduled_run_end": run_end,
                "evening_peak_unheated_c": dec_details.get("morning_dip_c"),
                "status_badge": dec_details.get("status"),
                "source": "Open HEMS Backwards Horizon Solver"
            }
        )

        # SENSOR 7: Active Dispatch Mode
        cur_slot = slots[0]
        results["dispatch_status"] = self.push_state(
            "sensor.openhems_dispatch_status",
            cur_slot.mode_code,
            {
                "friendly_name": "Open HEMS Dispatch Status",
                "icon": "mdi:tune-vertical",
                "current_mode_label": cur_slot.mode_label,
                "current_price_eur": cur_slot.price_eur,
                "current_solar_kw": cur_slot.solar_kw,
                "horizon_hours": plan.horizon_hours,
                "total_slots": len(slots),
                "generated_at": plan.generated_at,
                "source": "Open HEMS Dispatch Engine"
            }
        )

        # 8. Push 7-Day Real Metrics & Calibrated KPIs
        try:
            self.push_historical_7d_sensors(results)
        except Exception as e:
            print(f"[SensorPusher] Historical 7d push error: {e}", flush=True)

        return results

    def _fetch_ha_numeric_state(self, entity_id: str) -> Optional[float]:
        """Reads a numeric entity state from Home Assistant Core, or returns None if unavailable."""
        if not self.ha_url or not self.ha_token or not entity_id:
            return None
        url = f"{self.ha_url}/api/states/{entity_id}"
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self.ha_token}",
                    "Content-Type": "application/json",
                },
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=4, context=self.ssl_ctx) as r:
                state = json.loads(r.read().decode("utf-8")).get("state")
            if state in (None, "unknown", "unavailable"):
                return None
            return float(state)
        except Exception:
            return None

    def _load_dynamic_import_adders(self) -> Optional[Tuple[float, float]]:
        """
        Loads live (tax_electricity, markup_import) in EUR/kWh incl. VAT from Home Assistant
        entities configured in heatpump_config.json (or configured contract values if HA is
        unreachable). Never invents static/guessed tariffs.
        """
        from api.secrets_store import CONFIG_FILE, load_json

        cfg = load_json(CONFIG_FILE, default={})
        dt_cfg = cfg.get("dynamic_tariffs", {}) if isinstance(cfg, dict) else {}

        tax_ent = dt_cfg.get("tax_electricity_entity", "input_number.dynamic_energy_tax_electricity")
        markup_ent = dt_cfg.get("markup_import_entity", "input_number.dynamic_energy_markup_import")

        tax = self._fetch_ha_numeric_state(tax_ent)
        markup = self._fetch_ha_numeric_state(markup_ent)

        if tax is None and dt_cfg.get("fallback_tax_electricity") is not None:
            tax = float(dt_cfg["fallback_tax_electricity"])
        if markup is None and dt_cfg.get("fallback_markup_import") is not None:
            markup = float(dt_cfg["fallback_markup_import"])

        if tax is None or markup is None:
            return None
        return tax, markup

    def _load_calibrated_cops(self) -> Tuple[Optional[float], Optional[float]]:
        """
        Loads real calibrated (dhw_cop, cv_cop) from heatpump_model_parameters.json.
        Supports both top-level legacy keys and Open HEMS nested calibrated keys
        (dhw_cop.cop_50, heat_pump.average_heating_cop). Returns None if uncalibrated.
        """
        from api.secrets_store import PARAMS_FILE, load_json

        params = load_json(PARAMS_FILE, default={})
        if not isinstance(params, dict):
            return None, None

        def _valid_cop(val: Any, low: float, high: float) -> Optional[float]:
            try:
                f = float(val)
                return round(f, 2) if low <= f <= high else None
            except (TypeError, ValueError):
                return None

        dhw_section = params.get("dhw_cop") if isinstance(params.get("dhw_cop"), dict) else {}
        hp_section = params.get("heat_pump") if isinstance(params.get("heat_pump"), dict) else {}

        dhw_cop = _valid_cop(params.get("dhw_average_cop"), 1.2, 4.5)
        if dhw_cop is None:
            dhw_cop = _valid_cop(dhw_section.get("cop_50"), 1.2, 4.5)

        cv_cop = _valid_cop(params.get("heating_average_cop"), 1.5, 7.0)
        if cv_cop is None:
            cv_cop = _valid_cop(hp_section.get("average_heating_cop"), 1.5, 7.0)

        return dhw_cop, cv_cop

    def _query_openhems_influx(self, query: str) -> Optional[Dict[str, Any]]:
        """Queries the Open HEMS InfluxDB instance using configured credentials."""
        from api.secrets_store import CONFIG_FILE, load_json, load_secrets

        sec = load_secrets()
        inf_sec = sec.get("influxdb", {}) if isinstance(sec, dict) else {}
        pwd = (
            inf_sec.get("openhems_db")
            or inf_sec.get("local_ha_influxdb")
            or sec.get("influx_password", "")
        )
        if not pwd:
            return None

        cfg = load_json(CONFIG_FILE, default={})
        inf_cfg = cfg.get("influxdb", {}) if isinstance(cfg, dict) else {}
        base_url = str(inf_cfg.get("url", "http://a0d7b954-influxdb:8086")).rstrip("/")
        user = str(inf_cfg.get("username", "openhems"))
        db = str(inf_cfg.get("database", "openhems"))

        params = urllib.parse.urlencode({"u": user, "p": pwd, "db": db, "q": query})
        url = f"{base_url}/query?{params}"
        with urllib.request.urlopen(url, timeout=6) as r:
            return json.loads(r.read().decode("utf-8"))

    def push_historical_7d_sensors(self, results: Dict[str, bool]) -> None:
        """
        Pushes real 7-day cumulative energy, dynamic hourly electricity costs, and
        calibrated COP sensors to Home Assistant.

        Uses time-fraction mode integration:
            E_mode(h) = (sum(power_w for mode in h) / count_total_samples(h)) / 1000.0
        so partial-hour DHW/heating runs are never inflated to full-hour averages,
        and multiplies every hour by real hourly dynamic tariffs (never static rates).
        """
        q = (
            "SELECT mean(solar_w)/1000.0 AS solar_kwh, "
            "mean(p1_import_w)/1000.0 AS p1_imp_kwh, "
            "mean(p1_export_w)/1000.0 AS p1_exp_kwh, "
            "mean(total_house_w)/1000.0 AS house_kwh "
            "FROM energy_telemetry WHERE device_type = 'balance' AND time > now() - 7d "
            "GROUP BY time(1h) fill(none);"
            "SELECT count(power_w) AS n_tot "
            "FROM energy_telemetry WHERE device_type = 'heat_pump' AND time > now() - 7d "
            "GROUP BY time(1h) fill(none);"
            "SELECT sum(power_w) AS s_pw "
            "FROM energy_telemetry WHERE device_type = 'heat_pump' AND time > now() - 7d "
            "GROUP BY time(1h), mode fill(none);"
            "SELECT mean(price_eur) AS spot_eur "
            "FROM market_tariffs WHERE tariff_type = 'spot_electricity' AND time > now() - 7d "
            "GROUP BY time(1h) fill(none);"
        )
        res = self._query_openhems_influx(q)
        if not res or "results" not in res or len(res["results"]) < 4:
            return

        # 1. Parse hourly canonical power balance
        bal_by_hour: Dict[str, Dict[str, float]] = {}
        solar_7d = 0.0
        bal_series = res["results"][0].get("series", [])
        if bal_series:
            cols = bal_series[0].get("columns", [])
            for row in bal_series[0].get("values", []):
                row_map = dict(zip(cols, row))
                ts = row_map.get("time")
                if not ts:
                    continue
                sol = max(0.0, float(row_map.get("solar_kwh") or 0.0))
                p1_imp = max(0.0, float(row_map.get("p1_imp_kwh") or 0.0))
                p1_exp = max(0.0, float(row_map.get("p1_exp_kwh") or 0.0))
                house = max(0.0, float(row_map.get("house_kwh") or 0.0))
                bal_by_hour[ts] = {
                    "solar": sol,
                    "p1_imp": p1_imp,
                    "p1_exp": p1_exp,
                    "house": house,
                }
                solar_7d += sol

        # 2. Parse total heat pump sample counts per hour
        n_tot_by_hour: Dict[str, float] = {}
        cnt_series = res["results"][1].get("series", [])
        if cnt_series:
            for row in cnt_series[0].get("values", []):
                if row[0] and row[1] and row[1] > 0:
                    n_tot_by_hour[row[0]] = float(row[1])

        # 3. Parse time-fraction kWh per mode per hour
        mode_kwh_by_hour: Dict[str, Dict[str, float]] = {}
        for ser in res["results"][2].get("series", []):
            raw_mode = str(ser.get("tags", {}).get("mode", "")).lower()
            if raw_mode == "dhw":
                bucket = "dhw"
            elif raw_mode in ("heating", "cv"):
                bucket = "cv"
            elif raw_mode == "standby":
                bucket = "standby"
            else:
                continue
            for row in ser.get("values", []):
                ts, s_pw = row[0], row[1]
                n_tot = n_tot_by_hour.get(ts)
                if ts and s_pw is not None and n_tot and n_tot > 0:
                    kwh = max(0.0, (float(s_pw) / n_tot) / 1000.0)
                    mode_kwh_by_hour.setdefault(ts, {})[bucket] = (
                        mode_kwh_by_hour.get(ts, {}).get(bucket, 0.0) + kwh
                    )

        # 4. Parse real hourly dynamic spot prices (incl. BTW)
        spot_by_hour: Dict[str, float] = {}
        price_series = res["results"][3].get("series", [])
        if price_series:
            for row in price_series[0].get("values", []):
                if row[0] and row[1] is not None:
                    spot_by_hour[row[0]] = float(row[1])

        # 5. Integrate 7-day kWh and real hourly dynamic costs (gross & net after direct solar)
        adders = self._load_dynamic_import_adders()
        dhw_el_7d = 0.0
        cv_el_7d = 0.0
        standby_el_7d = 0.0

        dhw_cost_net = 0.0
        dhw_cost_gross = 0.0
        cv_cost_net = 0.0
        cv_cost_gross = 0.0
        standby_cost_net = 0.0
        standby_cost_gross = 0.0
        priced_hp_kwh = 0.0
        priced_hp_hours = 0
        missing_price_hours = 0

        for ts, modes in mode_kwh_by_hour.items():
            dhw_h = modes.get("dhw", 0.0)
            cv_h = modes.get("cv", 0.0)
            stby_h = modes.get("standby", 0.0)
            hp_h = dhw_h + cv_h + stby_h

            dhw_el_7d += dhw_h
            cv_el_7d += cv_h
            standby_el_7d += stby_h

            if hp_h <= 0.0:
                continue

            spot = spot_by_hour.get(ts)
            if adders is None or spot is None:
                missing_price_hours += 1
                continue

            tax_eb, markup_in = adders
            all_in_imp = spot + tax_eb + markup_in

            bal = bal_by_hour.get(ts)
            if bal:
                denom = max(bal["house"], hp_h)
                grid_share = min(1.0, bal["p1_imp"] / denom) if denom > 1e-6 else 1.0
            else:
                grid_share = 1.0

            dhw_cost_gross += dhw_h * all_in_imp
            dhw_cost_net += dhw_h * grid_share * all_in_imp
            cv_cost_gross += cv_h * all_in_imp
            cv_cost_net += cv_h * grid_share * all_in_imp
            standby_cost_gross += stby_h * all_in_imp
            standby_cost_net += stby_h * grid_share * all_in_imp
            priced_hp_kwh += hp_h
            priced_hp_hours += 1

        total_hp_kwh = dhw_el_7d + cv_el_7d + standby_el_7d
        has_real_cost = (adders is not None) and (priced_hp_hours > 0 or total_hp_kwh <= 0.0)

        total_cost_net = round(dhw_cost_net + cv_cost_net + standby_cost_net, 2) if has_real_cost else None
        total_cost_gross = round(dhw_cost_gross + cv_cost_gross + standby_cost_gross, 2) if has_real_cost else None
        weighted_avg_price = (
            round((dhw_cost_gross + cv_cost_gross + standby_cost_gross) / priced_hp_kwh, 4)
            if (has_real_cost and priced_hp_kwh > 0)
            else None
        )

        # 6. Load real calibrated COPs (no static 2.70 / 4.50 fabrication)
        dhw_cop, cv_cop = self._load_calibrated_cops()
        dhw_th_7d = round(dhw_el_7d * dhw_cop, 1) if dhw_cop is not None else None
        if cv_el_7d > 0.1:
            cv_status = "actief"
            cv_cop_state: Any = f"{cv_cop:.2f}" if cv_cop is not None else "onbekend"
            cv_th_7d = round(cv_el_7d * cv_cop, 1) if cv_cop is not None else None
        else:
            cv_status = "zomerstop actief"
            cv_cop_state = "inactief"
            cv_th_7d = 0.0

        results["dhw_7d"] = self.push_state(
            "sensor.openhems_dhw_7d_summary",
            dhw_th_7d if dhw_th_7d is not None else "unknown",
            {
                "friendly_name": "Open HEMS Warm Tapwater (7 Dagen)",
                "unit_of_measurement": "kWh",
                "thermal_kwh": dhw_th_7d,
                "electrical_kwh": round(dhw_el_7d, 1),
                "measured_cop": dhw_cop,
                "net_cost_eur": round(dhw_cost_net, 2) if has_real_cost else None,
                "gross_cost_eur": round(dhw_cost_gross, 2) if has_real_cost else None,
                "estimated_cost_eur": round(dhw_cost_net, 2) if has_real_cost else None,
                "source": "Open HEMS InfluxDB Historical Gate (Dynamic Hourly Tariffs)",
            },
        )
        results["cv_7d"] = self.push_state(
            "sensor.openhems_cv_7d_summary",
            cv_th_7d if cv_th_7d is not None else "unknown",
            {
                "friendly_name": "Open HEMS Woningverwarming CV (7 Dagen)",
                "unit_of_measurement": "kWh",
                "thermal_kwh": cv_th_7d,
                "electrical_kwh": round(cv_el_7d, 1),
                "measured_cop": cv_cop_state,
                "status": cv_status,
                "net_cost_eur": round(cv_cost_net, 2) if has_real_cost else None,
                "gross_cost_eur": round(cv_cost_gross, 2) if has_real_cost else None,
                "estimated_cost_eur": round(cv_cost_net, 2) if has_real_cost else None,
                "source": "Open HEMS InfluxDB Historical Gate (Dynamic Hourly Tariffs)",
            },
        )
        results["solar_7d"] = self.push_state(
            "sensor.openhems_solar_7d_summary",
            round(solar_7d, 1),
            {
                "friendly_name": "Open HEMS Zonne-opwek (7 Dagen)",
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "source": "Open HEMS InfluxDB Historical Gate",
            },
        )
        results["cost_7d"] = self.push_state(
            "sensor.openhems_heatpump_cost_7d",
            total_cost_net if total_cost_net is not None else "unknown",
            {
                "friendly_name": "Open HEMS Warmtepomp Stroomkosten (7 Dagen)",
                "unit_of_measurement": "€",
                "device_class": "monetary",
                "gross_cost_eur": total_cost_gross,
                "dhw_net_cost_eur": round(dhw_cost_net, 2) if has_real_cost else None,
                "cv_net_cost_eur": round(cv_cost_net, 2) if has_real_cost else None,
                "standby_net_cost_eur": round(standby_cost_net, 2) if has_real_cost else None,
                "dhw_kwh": round(dhw_el_7d, 2),
                "cv_kwh": round(cv_el_7d, 2),
                "standby_kwh": round(standby_el_7d, 2),
                "total_hp_kwh": round(total_hp_kwh, 2),
                "weighted_avg_price_eur_per_kwh": weighted_avg_price,
                "missing_price_hours": missing_price_hours,
                "source": "Open HEMS InfluxDB Historical Gate (Dynamic Hourly Tariffs)",
            },
        )
