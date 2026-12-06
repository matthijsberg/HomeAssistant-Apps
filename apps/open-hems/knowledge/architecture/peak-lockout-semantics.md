---
type: Invariant
title: Dynamic Peak Lockout Semantics & Contiguous Crest Windows
description: Distinction between macro-clustered peak pricing periods and economically optimized, Eco-comfort-bounded contiguous hard lockout crests in Open HEMS dispatch.
tags: [architecture, invariant, peak_detection, lockout, layer3]
status: stable
generated: { by: "agent:hermes", at: "2026-10-09T00:00:00Z" }
verified:
  - { by: "process:pytest_peak_detection", at: "2026-10-09T00:00:00Z" }
  - { by: "process:pytest_review_2026_10_09_regressions", at: "2026-10-09T00:00:00Z" }
sources:
  - id: peak-detection
    resource: layer3_scheduling/peak_detection.py
    title: Dynamic Peak Detection & Anti-Cycling Clustering
    author: agent:hermes
  - id: central-planner
    resource: layer3_scheduling/central_planner.py
    title: Canonical Multi-Domain Central Planner
    author: agent:hermes
---

# Dynamic Peak Lockout Semantics & Contiguous Crest Windows

## 1. Problem Context & Macro-Clustering
EPEX spot price profiles during morning (07:00–09:00) and evening (17:00–21:00) hours frequently present "camel-back" or jagged peaks, where price briefly dips across one or two 15-minute slots before rising again. Blind thresholding causes destructive compressor cycling (short-cycling) and violates Daikin minimum dwell times.

To solve this, `detect_dynamic_price_peaks` applies two-tier clustering:
1. **Macro Peak Envelope (`PeakPeriod`):** Encompasses the entire high-tariff regime for user awareness, visual grouping, and pre-heat coasting advice.
2. **Hard Lockout Crest (`hard_start_idx` to `hard_end_idx`):** Within each morning (`06:00–11:00`) and evening (`15:00–22:00`) spits window (splitting all-day high-price plateaus at the lowest-price midday slot), `optimize_peak_lockout_window` selects the contiguous verified-EPEX block maximizing net euro savings (`saving_eur`) while satisfying comfort, recovery headroom, and percentage-saving gates. With the heat pump's Eco comfort preset enabled (`peak_lockout.use_hp_eco_floor`, safely clamped to `[setpoint - 2.5 °C, setpoint - 0.5 °C]`), duration scales dynamically up to `peak_lockout.max_lockout_mins` (default 300 min / 5h); without an Eco preset it stays capped at 150 min (2.5h).

## 2. Invariants

### Invariant 1: Contiguous Hard Lockout Crest
Inside every recognized macro peak, there is **exactly one** contiguous hard lockout block defined by `hard_start_idx` and `hard_end_idx`. No gaps or re-engagement cycles are permitted within the same peak window.

### Invariant 2: Per-Slot Ground Truth (`slot_lockout_map` & `hard_lockout_slot_indices`)
The per-slot truth for dispatch is strictly represented by:
* `slot_lockout_map[slot_idx]`: Maps slot index to the controlling peak metadata.
* `hard_lockout_slot_indices`: Set of slot indices where compressor heating is hard-locked.

### Invariant 4: Dynamic Empirical Temp-vs-Power & Percentage Lockout Economics
Every candidate hard lockout crest is verified by an energy-conserving A/B counterfactual (`layer3_scheduling/lockout_economics.py`) backed by the self-learned outdoor-temperature vs. power and defrost model (`layer2_calibration/temp_power_model.py`, calibrated daily from InfluxDB telemetry):
* **Scenario B (Run-through / `advised_off` -> SG2):** Heat pump runs through the peak at peak tariffs, peak COP(T_out), and empirical peak defrost overhead.
* **Scenario A (Block / `forced_off` + Recovery):** Zero compressor draw during the peak; post-peak recovery replaces the exact net shifted thermal demand (minus passive envelope cooling credit) at post-peak tariffs (including solar surplus), post-peak COP(T_out), post-peak defrost overhead, plus the cold-start transient surge penalty.
* **Percentage Gate (`peak_lockout.min_saving_pct`, default `10.0%`):** A hard lockout is activated only when net relative saving exceeds `min_saving_pct` (with 2% in-flight anti-chatter hysteresis). Otherwise the candidate crest is downgraded to `advised_off` (run-through).

### Invariant 3: Universal Downstream Enforcement
All planning and control modules must strictly respect `hard_lockout_slot_indices`:
1. **DHW DP Optimizer:** Enforces $u_t = 0$ for all $t \in \text{hard\_lockouts}$.
2. **Baseline Feasibility:** The autonomous baseline solver respects the same lockouts.
3. **Space Heating Policy:** Coasting MPC must coast through the hard window without forcing heat pump runs.
4. **In-Flight Run Supervisor:** An active DHW run is **never** forced through a peak lockout; if an in-flight run encounters a hard lockout, it is released to SG1/SG2.
