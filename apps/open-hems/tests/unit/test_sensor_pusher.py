"""
Unit Tests for HomeAssistantSensorPusher
========================================
"""

import pytest
from unittest.mock import MagicMock, patch

from integrations.homeassistant.sensor_pusher import HomeAssistantSensorPusher
from models.canonical import CanonicalDispatchPlan, DispatchPlanSlot, DHWPlanSummary, StandardizedState


def test_sensor_pusher_initialization():
    pusher = HomeAssistantSensorPusher("https://172.30.32.1:8123", "fake_token_123")
    assert pusher.ha_url == "https://172.30.32.1:8123"
    assert pusher.ha_token == "fake_token_123"


def test_sensor_pusher_payload_generation():
    """Verify that push_plan_sensors builds correct entity states and calls push_state."""
    pusher = HomeAssistantSensorPusher("https://172.30.32.1:8123", "fake_token")

    # Mock push_state so we inspect calls without real network traffic
    pusher.push_state = MagicMock(return_value=True)

    dummy_slots = [
        DispatchPlanSlot(
            slot_idx=i,
            time_label=f"12:{i*15:02d}",
            dt_iso=f"2026-09-17T12:{i*15:02d}:00+02:00",
            price_eur=0.20,
            solar_kw=2.0,
            unallocated_kw=0.5,
            heating_kw=0.0,
            dhw_kw=1.0 if i == 0 else 0.0,
            net_import_kw=-0.5,
            mode_code=StandardizedState.NORMAL,
            mode_label="Normaal",
            color_hex="#10B981",
            tailwind_class="text-emerald-400",
            description="Test slot"
        )
        for i in range(4)
    ]

    dummy_plan = CanonicalDispatchPlan(
        generated_at="2026-09-17T12:00:00+02:00",
        horizon_hours=1.0,
        resolution_mins=15,
        is_fresh=True,
        freshness_age_seconds=0.0,
        dynamic_peaks=[],
        slots=dummy_slots,
        dhw_summary=DHWPlanSummary(
            planned_mode="normal",
            planned_mode_label="Normaal",
            color_hex="#10B981",
            tailwind_class="text-emerald-400",
            target_temp_c=50.0,
            run_start="04:45",
            run_end="05:45",
            run_duration_min=60,
            power_kw=1.8,
            total_stroom_kwh=1.8,
            spits_lockout_hours=2.5,
            dynamic_peaks=[],
            unheated_trajectory=[],
            counterfactual_reason="",
            arbitrage_saving_eur=0.50
        )
    )

    res = pusher.push_plan_sensors(dummy_plan)
    assert len(res) == 11
    assert all(res.values())
    assert pusher.push_state.call_count == 11

    # Verify entity IDs pushed
    called_entities = [call[0][0] for call in pusher.push_state.call_args_list]
    assert "sensor.openhems_energy_cost_24h_forecast" in called_entities
    assert "sensor.openhems_energy_consumption_24h_forecast" in called_entities
    assert "sensor.openhems_solar_production_24h_forecast" in called_entities
    assert "sensor.openhems_hems_savings_24h_forecast" in called_entities
    assert "sensor.openhems_heatpump_dispatch_24h_forecast" in called_entities
    assert "sensor.openhems_dhw_target_temperature" in called_entities
    assert "sensor.openhems_dispatch_status" in called_entities
    assert "sensor.openhems_dhw_7d_summary" in called_entities
    assert "sensor.openhems_cv_7d_summary" in called_entities
    assert "sensor.openhems_solar_7d_summary" in called_entities
    assert "sensor.openhems_heatpump_cost_7d" in called_entities


def test_historical_7d_partial_hour_modes_and_dynamic_costs():
    """
    Verify time-fraction integration prevents partial-hour DHW overcounting,
    uses real hourly dynamic prices with solar grid_share, and uses calibrated COPs.
    """
    pusher = HomeAssistantSensorPusher("https://172.30.32.1:8123", "fake_token")
    pushed = {}

    def _capture(entity_id, state, attributes):
        pushed[entity_id] = (state, attributes)
        return True

    # Hour 1: 60 samples total; 20 min DHW @ 2400W (0.80 kWh), 40 min heating @ 1200W (0.80 kWh)
    # House total = 2.0 kWh, P1 import = 1.0 kWh (50% direct solar -> grid_share = 0.5)
    # Spot incl BTW = 0.25, EB = 0.11085, markup = 0.0121 -> all_in = 0.37295 EUR/kWh
    # Gross: DHW = 0.80 * 0.37295 = 0.29836, CV = 0.80 * 0.37295 = 0.29836 -> total 0.59672 -> 0.60
    # Net (50% grid): DHW = 0.14918 -> 0.15, CV = 0.14918 -> 0.15 -> total 0.29836 -> 0.30
    fake_influx = {
        "results": [
            {
                "series": [
                    {
                        "columns": ["time", "solar_kwh", "p1_imp_kwh", "p1_exp_kwh", "house_kwh"],
                        "values": [["2026-11-28T12:00:00Z", 1.2, 1.0, 0.2, 2.0]],
                    }
                ]
            },
            {
                "series": [
                    {
                        "columns": ["time", "n_tot"],
                        "values": [["2026-11-28T12:00:00Z", 60]],
                    }
                ]
            },
            {
                "series": [
                    {
                        "tags": {"mode": "dhw"},
                        "columns": ["time", "s_pw"],
                        "values": [["2026-11-28T12:00:00Z", 20 * 2400.0]],
                    },
                    {
                        "tags": {"mode": "heating"},
                        "columns": ["time", "s_pw"],
                        "values": [["2026-11-28T12:00:00Z", 40 * 1200.0]],
                    },
                ]
            },
            {
                "series": [
                    {
                        "columns": ["time", "spot_eur"],
                        "values": [["2026-11-28T12:00:00Z", 0.25]],
                    }
                ]
            },
        ]
    }

    with (
        patch.object(pusher, "push_state", side_effect=_capture),
        patch.object(pusher, "_query_openhems_influx", return_value=fake_influx),
        patch.object(pusher, "_load_dynamic_import_adders", return_value=(0.11085, 0.0121)),
        patch.object(pusher, "_load_calibrated_cops", return_value=(2.20, 4.40)),
    ):
        results = {}
        pusher.push_historical_7d_sensors(results)

    assert pushed["sensor.openhems_dhw_7d_summary"][1]["electrical_kwh"] == 0.8
    assert pushed["sensor.openhems_dhw_7d_summary"][1]["measured_cop"] == 2.2
    assert pushed["sensor.openhems_dhw_7d_summary"][0] == 1.8  # 0.8 * 2.2 = 1.76 -> 1.8
    assert pushed["sensor.openhems_dhw_7d_summary"][1]["net_cost_eur"] == 0.15
    assert pushed["sensor.openhems_dhw_7d_summary"][1]["gross_cost_eur"] == 0.3

    assert pushed["sensor.openhems_cv_7d_summary"][1]["electrical_kwh"] == 0.8
    assert pushed["sensor.openhems_cv_7d_summary"][1]["measured_cop"] == "4.40"
    assert pushed["sensor.openhems_cv_7d_summary"][0] == 3.5  # 0.8 * 4.4 = 3.52 -> 3.5
    assert pushed["sensor.openhems_cv_7d_summary"][1]["net_cost_eur"] == 0.15

    assert pushed["sensor.openhems_heatpump_cost_7d"][0] == 0.3
    assert pushed["sensor.openhems_heatpump_cost_7d"][1]["gross_cost_eur"] == 0.6
    assert pushed["sensor.openhems_heatpump_cost_7d"][1]["total_hp_kwh"] == 1.6
    assert pushed["sensor.openhems_heatpump_cost_7d"][1]["missing_price_hours"] == 0


def test_historical_7d_missing_prices_never_fabricates_static_costs():
    """When market_tariffs or COP calibration is missing, push 'unknown' instead of static fallbacks."""
    pusher = HomeAssistantSensorPusher("https://172.30.32.1:8123", "fake_token")
    pushed = {}

    def _capture(entity_id, state, attributes):
        pushed[entity_id] = (state, attributes)
        return True

    fake_influx = {
        "results": [
            {"series": []},
            {"series": [{"columns": ["time", "n_tot"], "values": [["2026-11-28T12:00:00Z", 60]]}]},
            {"series": [{"tags": {"mode": "heating"}, "columns": ["time", "s_pw"], "values": [["2026-11-28T12:00:00Z", 60 * 1000.0]]}]},
            {"series": []},  # No spot prices
        ]
    }

    with (
        patch.object(pusher, "push_state", side_effect=_capture),
        patch.object(pusher, "_query_openhems_influx", return_value=fake_influx),
        patch.object(pusher, "_load_dynamic_import_adders", return_value=(0.11085, 0.0121)),
        patch.object(pusher, "_load_calibrated_cops", return_value=(None, None)),
    ):
        pusher.push_historical_7d_sensors({})

    assert pushed["sensor.openhems_heatpump_cost_7d"][0] == "unknown"
    assert pushed["sensor.openhems_heatpump_cost_7d"][1]["missing_price_hours"] == 1
    assert pushed["sensor.openhems_cv_7d_summary"][0] == "unknown"
    assert pushed["sensor.openhems_cv_7d_summary"][1]["estimated_cost_eur"] is None
