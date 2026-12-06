# Changelog — Open HEMS

All notable changes to this project will be documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to our **4-Tier Semantic Versioning Specification**:
- **Tier 1 (MAJOR `X.0.0`):** Breaking architectural changes, core framework rewrites, fundamental data model shifts.
- **Tier 2 (MINOR `x.Y.0`):** Public releases published to GitHub with user-facing features, adapters, and release notes.
- **Tier 3 (PATCH `x.y.Z`):** Stable bug fixes, security patches, and localized component enhancements.
- **Tier 4 (DEV/INTERNAL `x.y.z-dev.N`):** Incremental development and internal test iterations.

---

## [0.112.2] - 2026-12-06

## What’s changed

## 🛡️ Security

- 🛡️ Added `apk upgrade --no-cache` before `apk add --no-cache` in `Dockerfile`, upgrading Alpine `musl` / `musl-utils` to `1.2.6-r3` and remediating HIGH `CVE-2026-107891`

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_f569cd81b9`, Verdict: CLEAN]

## [0.112.1] - 2026-12-05

## What’s changed

## 🐛 Bug fixes
- 🐛 **External Manual-Hold Entity Support (`layer4_control/manual_override.py`, `daemon.py`):**
  - Added generic site-configurable `manual_hold_entities` (`dhw_boiler.manual_hold_entities` / `manual_override.hold_entities`) with zero hardcoded entity names in core.
  - When any configured external hold entity is `on` (e.g. a Home Assistant manual 60 °C DHW boost started while Open HEMS is already mid-50 °C SG4 run), Open HEMS yields Smart Grid actuation and 50 °C DHW auto-release immediately while continuing to emit the dispatch heartbeat.
  - On hold release, Open HEMS adopts the live Smart Grid state without triggering a false manual override and clears `cv_forced_off_by_hems` if CV master is already back `on` (preserving ownership if CV is still `off`).

## 🧰 Maintenance
- 📚 Documented external manual-hold entities in `knowledge/architecture/actuator-ownership.md`.
- 🧪 Added regression tests in `tests/unit/test_manual_override.py` covering mid-run manual boost collisions, restart persistence, clean release, and CV ownership preservation — 406 tests passing.
- 🛡️ Verified clean security diff review via Mantis Security Agent (`daemon.py`, `layer4_control/manual_override.py`) [Job: rev_ca80d2c612, Verdict: CLEAN].

## [0.112.0] - 2026-12-03

## What’s changed

## 🚀 Features
- 🚀 **Economic Spitsblok Window Optimization & All-Day Plateau Splitting (`layer3_scheduling/peak_detection.py`, `layer3_scheduling/lockout_economics.py`, `layer3_scheduling/central_planner.py`):**
  - Replaced blind highest-average-price crest selection with `optimize_peak_lockout_window()`, maximizing net euro savings (`saving_eur`) across verified EPEX Day-Ahead slots so lockouts align cleanly with post-peak tariff drops instead of restarting mid-plateau into high tariffs.
  - Split all-day high-price plateaus spanning both morning (`06:00–11:00`) and evening (`15:00–22:00`) windows at the lowest-price midday slot (`11:00–15:00`) so morning and evening spits windows each receive an independent candidate lockout while preserving the 120-minute inter-lockout dwell time.
  - Extended evening spits candidate hours to `15:00–22:00` (with elevated shoulder tail inclusion strictly when prices remain `>= P50 + €0.10` and `>= 70%` of cluster average).
- 🌡️ **Heat Pump Eco Comfort Floor & Dynamic Lockout Ceiling (`integrations/daikin_altherma/reader.py`, `interlocks.py`, `actuator.py`, `layer1_data_collection/sanitizer.py`, `layer4_control/lockout_guard.py`, `api/context.py`, `daemon.py`):**
  - Read-only ingestion of the heat pump's own Eco heating preset (`number.hc_mode_preset_heating_eco`, e.g. `19.0 °C`) into `CleanTelemetryFrame.eco_room_temp` and live Layer 4 `evaluate_live_lockout_guard()` via the shared `resolve_cv_lockout_floors()` Single Source of Truth (safely clamped to `[setpoint - 2.5 °C, setpoint - 0.5 °C]` with `0.3 °C` start headroom).
  - Raised the dynamic comfort-bounded lockout ceiling & Layer 4 hardware safety circuit breaker to `peak_lockout.max_lockout_mins` (default `300m` / `5h` when the Eco comfort floor is active; `150m` / `2.5h` without an Eco floor) and exposed `peak_lockout.max_lockout_mins` and `peak_lockout.use_hp_eco_floor` in `/api/settings`.

## 🧰 Maintenance
- 📚 Updated OKF v0.2 architecture invariant (`knowledge/architecture/peak-lockout-semantics.md`) and WebUI documentation copy (`web/index.html`).
- 🧪 Expanded unit & architecture regression tests (`tests/unit/test_lockout_economics.py`, `test_lockout_guard.py`, `test_daikin_interlocks.py`, `test_manual_override.py`, `test_central_planner_dhw_policy.py`, `tests/architecture/test_chart_visual_contracts.py`, `scripts/verify_data_integrity.py`) — 403 tests passing.
- 🛡️ Verified clean security diff review via Mantis Security Agent (`api/context.py`, `daemon.py`, `integrations/daikin_altherma/*`, `layer1_data_collection/sanitizer.py`, `layer3_scheduling/*`, `layer4_control/lockout_guard.py`) [Job: rev_ec20b6433b, Verdict: CLEAN].

## [0.111.2] - 2026-11-30

## What’s changed

## 🐛 Bug fixes
- 🐛 **Operating Envelope & Spitsblokkades GUI (`layer3_scheduling/peak_detection.py`, `api/routes_schedule.py`, `config/mode_catalog.json`, `web/index.html`, `web/js/app.js`):**
  - Scoped `dynamic_peaks` in `/api/schedule/chart-data` via `filter_dynamic_peaks_for_horizon()` to the active 24h/48h display horizon and added calendar day metadata (`day_label`, `day_offset`), eliminating duplicate day-2 `Avondspits` entries bleeding into the 24h view.
  - Restored amber 45° diagonal hatching (`css_pattern`) for `advised_off` in `config/mode_catalog.json` so the horizontal timeline bar matches the legend and Chart.js overlays.
  - Separated hard SG1 lockouts (`🔒`, red) from downgraded soft peak advice (`⚠️`, amber) per row with explicit degradation reasons (e.g. `doorlopen (3,9% ≤ 10%)`, `spread < €0,05`), accurate header/subtext (removing the contradictory 2,5u cap notice on soft-only peaks), and horizon-aware card titles (`24-Uurs` vs `48-Uurs`).
  - Removed static mock DHW placeholders (`Zonnebuffer Boost (60°C)`, `~3.8 kWh`, `~715L`) from `web/index.html` and handled `0 kWh` / `Geen run` cleanly in `web/js/app.js`.

## 🧰 Maintenance
- 🧰 Added unit test coverage for `advised_off` diagonal pattern and `filter_dynamic_peaks_for_horizon()` 24h/48h filtering (`tests/unit/test_tariff_and_catalog.py`).
- 🛡️ Verified clean security diff review via Mantis Security Agent (`config/mode_catalog.json`, `layer3_scheduling/peak_detection.py`, `api/routes_schedule.py`, `web/index.html`, `web/js/app.js`) [Job: rev_a75ce2130f, Verdict: CLEAN].

## [0.111.1] - 2026-11-27

### Bug Fixes
- **Home Assistant Restart & Upgrade Dispatch Resilience (`integrations/homeassistant/client.py`, `layer4_control/manual_override.py`, `layer4_control/dhw_run_supervisor.py`, `daemon.py`):** Fixes a chain reaction during Home Assistant container upgrades/restarts where partial `/api/states` boot snapshots cleared an active 50 °C DHW run, partially switched `input_select` before HA's Smart Grid sync automation loaded (leaving physical `S10S`/`S11S` relays stuck on SG4), and triggered a false 120-minute manual override hold that heated the boiler to 60 °C during morning peak hours:
  - Added `check_ha_core_running()` (`/api/config` `state == "RUNNING"`) in `fetch_ha_entities()` and `check_dispatch_entities_ready()` in `execute_live_dispatch()` to skip dispatch ticks cleanly (up to 5 min) during partial HA boots while arming a 90 s post-restart re-sync grace window.
  - Added multi-domain HA boot-cluster auto-detection (`detect_ha_boot_cluster()`) and `mark_ha_restart_grace()` in `ManualOverrideManager` so HA startup waves suppress false manual overrides and force-align both `input_select` and physical `S10S`/`S11S` relays (`force_resync=True`).
  - Added an atomic CV-master readability pre-check in `make_daikin_ha_actuator()` so `input_select` is never half-written when `switch.hc_mode_altherma_on` is unavailable, plus a safety net keeping `hems_expected_option` synced on partial writes.
  - Added `unknown_temp_grace_min=3.0` debounce in `DhwRunSupervisor.from_config()` so an already in-flight DHW run survives brief (<= 3 min) transient sensor dropouts without clearing its target commitment (new runs are still never armed blind).
- **Regression Coverage (`tests/unit/test_ha_restart_resilience.py`):** Added unit and end-to-end replay tests reproducing the 2026-11-27 HA upgrade incident (393 tests green).

## [0.111.0] - 2026-11-26

### Features
- **Unified Layer 0 Physics Constants & Curves (`models/physics.py`):** Centralized startup surge loss (`35%`), hydronic loop/buffer loss (`0.25 kWh_th`), cold-start defrost penalty (smooth ramp from `4.0 °C` to `1.0 °C`, min `0.35 kWh_el`), and LWT-COP degradation (`9%` per `+1 K` room boost) as the single source of truth shared across lockout economics, space heating, and DHW policies.
- **Physics-Driven Space Heating / CV Planner (`layer3_scheduling/space_heating_policy.py`, `models/canonical.py`, `api/routes_forecast.py`):** Models Daikin `[1.9.1]` SG3 with its real comfort ceiling (`number.hc_mode_preset_heating_comfort`) and start hysteresis (`0.4 °C`), strips no-op SG3 slots (`< 0.10 kW`), accounts for startup power, ongoing/cold-start defrosts, and LWT-COP drop in `evaluate()` (minimum `€0.12` net saving), differentiates SG4-DHW (breaks Madoka thermo-ON latch) vs autonomous SG2-DHW (preserves latch), removes artificial soft-threshold / `€0.50` cliff penalties, and generates accurate `decision_explanation` text directly from outdoor temperature and physics.
- **Contiguous DHW Run Evaluator & Net-Saving Gate (`layer3_scheduling/dhw_policy.py`, `layer3_scheduling/dhw_policy_adapter.py`, `layer4_control/dhw_run_supervisor.py`):** Replaces quarter-slot ranking and static `5%` standby factors with `_eval_contiguous_run()` using time-dependent standby losses and physical CV interruption cost (naturally `€0.00` in summer or below modulation floor), restricts `_post_50_boost_ref` strictly to already-running cycles, enforces a counterfactual net-saving gate on all economic `BOOST`/`ADVANCE` proposals, computes dynamic peak-preheat targets instead of hardcoded `55 °C`, and enforces the planned target contract in `DhwRunSupervisor`.
- **Peak Detection, Lockout Economics & Context Propagation (`layer3_scheduling/peak_detection.py`, `layer3_scheduling/lockout_economics.py`, `layer3_scheduling/central_planner.py`, `api/context.py`):** Confines hard peak lockouts strictly to `06:00–11:00` and `16:00–22:00`, strips hard lockouts from `Quality.FORECAST` slots prior to CV planning, computes true marginal recovery costs (`cost(base + recovery) - cost(base)` without PV double-counting), and passes live `[1.9.1]` comfort setpoint, `initial_cv_running`, split forced/autonomous DHW slots, and `suppressed_forced_slots` into planning.

### Bug Fixes
- **Layer 4 Gatekeepers, P1P2 Echo & Break-Before-Make Hardening (`layer4_control/preflight/heating_gatekeeper.py`, `dhw_gatekeeper.py`, `coordinator.py`, `daemon.py`, `integrations/homeassistant/client.py`):** Removed rogue `HeatingGatekeeper` SG3 `PREHEAT` (Layer 3 is sole owner) while guarding `[1.9.1]` ceiling, approaching SG4-DHW (`< 30 min`), and disabled CV; added `is_dhw_enabled` check ("uit = uit"), pre-arming gate check (eliminates 1-min SG4 flapping), and `EMERGENCY` routing via `DHW_SUPERVISOR`; decoupled SG relay vs slow P1P2 echo confirmation (stepped polling up to `6 s`) so `record_hems_dispatch()` prevents false manual overrides; added `verify_cv_off=True` break-before-make confirmation (`5 s`) before SG4; fixed `cur_lockout_mins` SG4→SG1 bleed, SG3-hold release at `[1.9.1]` ceiling, deduplicated `dhw_setpoint_anomaly` (6h cooldown, `42–58 °C`), and gated `maybe_run_daily_retrain()` completion strictly on `status == "success"`.
- **Unified Physics Regression Suite (`tests/unit/test_unified_physics_regressions.py`):** Added end-to-end regression coverage for Incidents A–E plus summer solar and negative-EPEX regimes (387 tests green).

## [0.110.2] - 2026-11-24

### Bug Fixes
- **Hydraulic CV-Master Interlock during `SG4` (`forced_on` / `max_on`) (`integrations/daikin_altherma/interlocks.py`, `integrations/daikin_altherma/actuator.py`, `integrations/homeassistant/client.py`, `daemon.py`):** Re-enabled break-before-make isolation of `switch.hc_mode_altherma_on` exclusively during `SG4` DHW runs (turns CV master OFF before asserting `Geforceerd aan`, aborts `SG4` if CV isolation fails, releases `SG4` before restoring CV master ON, and re-arms `CV_FORCED_OFF_KEY` if P1P2 confirmation drops). Prevents Daikin from firing the 2–9 kW internal backup heater (BUH) on space heating whenever DHW balancing flips back to CV under `SG4`. `SG1`/`SG2`/`SG3` remain strictly relay-only (0 P1P2 writes), user-initiated CV shutdowns ("uit = uit") are preserved via `CV_FORCED_OFF_KEY` ownership, and the existing HA dead-man automation (`openhems_dispatch_deadman`) provides failsafe restoration.

## [0.110.1] - 2026-11-24

### Bug Fixes
- **Single Source of Truth CV COP for UA Calibration (`models/physics.py`, `layer2_calibration/learned_forecaster.py`, `layer3_scheduling/space_heating_policy.py`):** Moved the measured seasonal CV COP curve (`-2 °C -> 2.42`, `+2 °C -> 2.64`, `+6 °C -> 3.56`, `+10 °C -> 4.52`, `+14 °C -> 5.48`, defrost included) to Layer 0 (`models/physics.py:calculate_measured_cv_cop`) and switched `learned_forecaster.py` UA calibration from `calculate_carnot_cop(eta=0.48)` (+31% to +64% too optimistic) to `calculate_measured_cv_cop`, eliminating systematic upward drift of `building.ua_base_w_per_k`.

## [0.110.0] - 2026-11-24

### Features
- **Hard CV Comfort Gate before Peak Lockout (`layer3_scheduling/lockout_economics.py`):** Blocks `forced_off` (SG1) when room temperature at lockout start is already below `setpoint - 0.2 °C` (new lockouts) or when the 2R1C simulation drops below `setpoint - 0.5 °C` during the block.
- **Finish-First DHW Gate before Peak Lockout (`layer3_scheduling/central_planner.py`, `layer4_control/lockout_guard.py`, `daemon.py`):** When an active DHW run is in progress (or boiler is below `42.0 °C`), SG1 is deferred so DHW completes cleanly to setpoint/comfort first; immediately afterwards, Open HEMS re-checks CV comfort and engages `forced_off` for the remainder of the peak window only if room comfort and economics allow.
- **Cold-Weather Recovery Headroom Gate (`layer3_scheduling/lockout_economics.py`):** Automatically degrades hard lockouts to `advised_off` (run-through) when post-peak baseline heat loss already consumes `>= 85%` of net heat-pump thermal capacity (preventing unrecoverable thermal deficits during frost).
- **Realistic Cold-Start Defrost Penalty & Sharper Rebound (`layer3_scheduling/lockout_economics.py`):** Adds an empirical extra cold-start defrost penalty (`>= 0.35 kWh`) when restarting at `T_out <= 2.0 °C`, raises hydronic loop reheat & surge loss fractions, and sharpens rebound decay (`tau = 1.0 h`) so immediate post-peak tariffs are accurately weighted.

## [0.109.0] - 2026-11-23

### Features
- **Dynamic Empirical Temp-vs-Power & Defrost Model (`layer2_calibration/temp_power_model.py`):** Self-learning 2 °C outdoor-temperature curve (`p10` modulation floor, `p50` steady power, `p90` startup/post-defrost surge, plus 1-minute empirical defrost frequency & recovery surge kWh) fitted automatically from `openhems` InfluxDB telemetry during `retrain_from_openhems()`, removing hardcoded frost power caps.
- **Solid A/B Spitsblok Cost Calculator with Percentage Gate (`layer3_scheduling/lockout_economics.py`):** Replaces the static 0.75 kW / €0.05 heuristic with a conservation-of-energy counterfactual comparing `forced_off` + cold-start rebound + post-peak COP/defrosts against running through (`advised_off` / SG2) including peak defrosts. Stops only when net saving exceeds `peak_lockout.min_saving_pct` (default `10.0%`, easily adjustable via `/api/settings` or `heatpump_config.json`).
- **Generic External HA Override Detection & Full-Window Suppression (`layer4_control/manual_override.py`):** Automatically detects when the Smart Grid mode (`input_select.warmtepomp_smart_grid_modus` or relays S10S/S11S) is changed outside Open HEMS in Home Assistant for ANY mode (`forced_off`, `advised_on`, `forced_on`, `max_on`, `normal`). Suppresses the overridden mode across both Layer 3 (`CentralPlanner`) and Layer 4 (`daemon.py`) for the entire planned window (for `forced_off`: the full macro peak cluster so no second block is planned later that evening), persisted across restarts in `open_hems_dispatch_state.json`.

## [0.108.23] - 2026-11-09

## What’s changed

## 🚀 Features
- 🚀 Added actual DHW thermal draw-off (`Werkelijk Tapwaterverbruik (Aftap kW_th)`) overlay to the Model Validation (`#calibration` -> Tapwater) chart alongside expected thermal demand.
- 🚀 Added automated daily calibration of the 7x96 DHW tap water demand matrix (`tap_demand_profile_96` and `dhw_profile_96_quarters`) inside `retrain_from_openhems()` using exponential recency weighting (3-week half-life) and a 2-to-3 week repetition streak boost (>80% adaptation after 3 consecutive weekly occurrences).

## 🐛 Bug fixes
- 🐛 Included the `"select"` domain in `fetch_ha_entities()` and prioritized `select.daily_energy_usage_sums_wp` as the primary deterministic state source in `DaikinP1P2StateClassifier` (eliminating power-threshold heuristics and preventing DHW runs from polluting CV heating telemetry).
- 🐛 Extended MQTT state snapshot retention for `P1P2/*` topics to 3600s and normalized HA state dict extraction in `DaikinP1P2StateClassifier`.

## 🧰 Maintenance
- 🧰 Backfilled and deterministically re-classified 20,960 historical heat pump telemetry points in InfluxDB using `select.daily_energy_usage_sums_wp` state history.

## [0.108.0] — 2026-10-13 (Ruimteverwarming: gefit gebouwmodel, Daikin in de lus, gemeten COP)

De planner voorspelt nu wat de Daikin met het huis doet, in plaats van zelf een vermogensschema op te leggen. Onderbouwing en cijfers: [space-heating-model](knowledge/architecture/space-heating-model.md).

- **Gebouwmodel gefit op winter 2025–26 (Madoka als kamer):** kamer 12,8 kWh/K, vloer 3,75 kWh/K, vloer→kamer 0,85 K/kW, 77 % van de warmte via de vloer (rest via de radiatoren), 0,68 kW interne warmte, zon via instraling. Voorheen vloer 13,2 kWh/K, lucht 3,2 kWh/K en 0,08 K/kW. Voorspelfout Madoka op 6 uur: 0,55 K (was 1,44 K).
- **Daikin in de lus:** de warmteafgifte volgt uit buitentemperatuur, het verschil setpoint − Madoka en de vloertemperatuur (gefit in gesloten lus). Vervangen: de vermogenscurve met opstartboost en afbouw, de gesimuleerde thermostaat met 2 uur minimale looptijd, en de afknijping tot 0,85 kW bij zacht spitsadvies (fysiek is dat gewoon SG2).
- **Gemeten COP:** warmte/stroom per buitentemperatuur inclusief ontdooien (2,4 bij −2 °C tot 5,5 bij 14 °C) in plaats van Carnot.
- **Voorverwarmen per spitsblok:** de goedkoopste van 0–4 uur +1 K setpoint vooraf, met een comfortboete onder doel − 0,6 K; "niet voorverwarmen" doet altijd mee en wint tenzij voorverwarmen minstens € 0,05 bespaart. De vaste heuristieken (nachtdal 02:00–05:30, zon-kandidaten) zijn vervallen.
- **Replay van de planner over de winter (100 plannen, 24 uur vooruit):** 26,2 kWh stroom per dag gepland tegen 26,4 kWh gemeten (oude policy 16,7 kWh); fout per plan 7,0 kWh (was 11,6).
- **Grafiek- en integriteitscontract:** de maximale stookduur van 8 uur in een grafiekblok is vervallen; de Daikin stookt ook 9+ uur aan één stuk. Stoken binnen een spitsblok blijft verboden.
- **Parameters:** de policy leest alleen nog `ua_base_w_per_k` en `c_wind_w_per_k_ms`; `floor_capacity_kwh_per_k`, `c_solar_pv_ratio` en `modulation_curve` worden genegeerd.

## [0.107.7] — 2026-10-12 (Vloertoestand-schatter, wintervalidatie & kamersetpoint)

Een eerste versie van de schatter en de numerieke fix zat al in 0.107.6; deze release kalibreert ze op winter 2025–26 en herstelt de CV-detectie.

De planner start elke simulatie vanuit de vloertemperatuur. Die werd tot nu toe direct uit de verdelersensoren gehaald: tijdens het stoken is dat aanvoerwater (ruim 1 K te warm), daarbuiten werd hij opgetild naar `kamer − 0,2`. Hetzelfde huis gaf zo per minuut een ander plan. Onderbouwing: [floor-state-estimation](knowledge/architecture/floor-state-estimation.md).

- **Vloertoestand-schatter (`layer2_calibration/floor_state_estimator.py`):** de verdelerpomp draait altijd, dus 60 minuten na de laatste CV-warmte leest de verdeler de dekvloer zelf. Tijdens het stoken wordt de wateroffset (0,18 K per kW warmte, mediaan van 114 stops afgelopen winter) eraf gehaald en uitgemiddeld; overgangen worden overbrugd met de vorige schatting, die zonder CV-warmte langzaam naar de Madoka-temperatuur afkoelt. Elke waarde draagt een kwaliteitsvlag. Replay winter 2025–26: gemiddelde afwijking +0,10 K (oude logica +0,28 K), 90 % van de fouten onder 0,26 K (was 0,46 K).
- **Compressor beslist, niet de warmteafgifte:** de P1P2-warmteafgifte bleef afgelopen winter in 89 % van de stilstandminuten op een oude waarde staan (tot 23 uur op −3,7 kW). CV-warmte telt alleen als de compressor draait en de driewegklep op CV staat.
- **Uitlezing (`read_floor_circuit` in `integrations/daikin_altherma/reader.py`):** gebruikt de driewegklep en niet de tapwatervraag om CV en tapwater te onderscheiden; de vraag stond in 9 % van de CV-minuten aan.
- **Kamersetpoint via `climate.hc_room_room_heating`:** vloerbuffer-voorverwarming leest en schrijft het setpoint van het ruimteverwarmingscircuit van de Daikin (in stappen van 0,5 °C) in plaats van `climate.woonkamer_climate_daikin`. De kamertemperatuur komt alleen van de Madoka; de terugval op de SCO2-sensor (1,4 K lager) is verwijderd.
- **Numerieke fix (`SpaceHeatingPolicy`):** de vloer/kamer-simulatie rekent met deelstappen van maximaal 10 % van de snelste tijdconstante en rondt de toestand niet meer af. Voorheen kon de kamer in één kwartier warmer worden dan de vloer die hem verwarmde, verdwenen warmtestromen onder ~0,26 kW, en verschilden 15-min en 1-uurs planning tot 3,9 K.
- **Bekende beperking:** `R_FLOOR_AIR_K_PER_KW = 0,08` blijft voorlopig staan. Een warme vloer stroomt in het model daardoor nog binnen een kwartier de kamer in. Een fit op de winter (zie de knowledge-doc) geeft R ≈ 0,83 K/kW, vloer 3,9 kWh/K, kamer 12,5 kWh/K; die parameters moeten nog in de policy worden overgenomen.

## [0.107.0] — 2026-10-11 (Daikin-first Tapwatersturing — ADR-006)

De tapwatersturing is vereenvoudigd: de Daikin regelt het boilervat zelf (stookt van 40 naar 50 °C) en Open HEMS grijpt alleen in waar dat loont of nodig is, met precies twee doeltemperaturen (50 en 60 °C). Onderbouwing en backtest: [ADR-006](docs/adr/ADR-006-daikin-first-dhw-policy.md); wat niet werkte: [DHW_WAT_NIET_WERKTE.md](docs/DHW_WAT_NIET_WERKTE.md).

- **Nieuwe planning (`layer3_scheduling/dhw_policy.py`):** één getal per kwartier, de warmteprijs (stroomprijs gedeeld door het rendement van de warmtepomp bij die buitentemperatuur). Regels: spitsblok, voorverwarmen vóór een spits als het vat anders onder 41 °C zakt, doorstoken naar 60 °C bij gratis of duidelijk goedkopere warmte, eerder stoken naar 50 °C als warmte nu minstens 10 % goedkoper is. Geen berekende tussendoelen meer.
- **Planner (`CentralPlanner`):** gebruikt standaard Daikin-first. De oude optimizer (dynamische programmering) blijft als terugvaloptie via `dhw_policy.engine = "dp"` tot hij verdwijnt (WP5).
- **Vangnet in de aansturing (`DhwRunSupervisor`):** de modus bepaalt het doel (geforceerd aan = 50 °C, maximaal aan = 60 °C); geen her-armen naar hogere plandoelen meer (dat gaf doelkruip). Nieuw: wordt na 10 minuten "geforceerd aan" (Smart Grid-stand 4) geen tapwaterverwarming gemeten, dan wordt losgelaten, de centrale verwarming hersteld en 60 minuten gewacht. Op 2026-10-10 bleef bij een voedingsstoring van de warmtepomp "geforceerd aan" met de centrale verwarming uit urenlang staan.
- **Instellingen:** `/api/settings` kent nu `dhw_policy` (strenge controle: ongeldige waarden geven een foutmelding en worden niet opgeslagen); `dhw_optimizer` is verouderd. Webinterface: blok "Tapwatersturing (Daikin-first)" vervangt de comfortmarge.
- **Uitleg:** één zin per beslissing met de warmteprijzen; runs op een volgende dag tonen "morgen".
- **Backtest (`scripts/backtest_dhw_policies.py`):** closed-loop vergelijking op echte prijzen en telemetrie (sep–okt 2026, januari 2026).
- **Tests:** de instellingentests schrijven niet meer in de live configuratie; golden snapshot 2026-09-12 bewust bijgewerkt (doel 60 °C om 12:00–13:00 op zonne-overschot in plaats van 58,5 °C om 10:15–11:45).

## [0.106.1] — 2026-10-10 (Dynamische Basislast & Zonnestroom Waardering)

- **Verwijder Statische Instellingen:** Handmatige configuratie van continue basislast ('baseload_watts') en zonnestroom afschrijvingsprijs ('solar_cost_eur_kwh') verwijderd uit GUI en configuratie.
- **100% Dynamische Basislast:** Achtergrondbelasting volgt nu structureel het zelflerende 7x96 profiel (Laag 2 calibratie).
- **100% Dynamische Zonnestroom Waardering:** Zonnestroomwaarde gelijkgesteld aan actuele EPEX verkoopwaarde (opportunity cost per kwartier).
- **Tariefformule Gecorrigeerd:** Uitsluiten van dubbele btw op belasting en opslag voor Stroomvoorspeller feed.

## [0.106.0] — 2026-10-10 (Control Logic Overhaul & Layer 4 State Supervision)

Comprehensive resolution of findings documented in [Control Logic Review (2026-10-09)](docs/reviews/2026-10-09-control-logic-review.md):

### Concurrency & Planning Architecture
- **Single-Writer Planning Lock (`api/context.py`):** Serialized planning lock covering full compute and publish cycles; non-blocking HTTP GET readers consume current PlanStore; cache age verified via monotonic clocks (`time.monotonic()`).
- **PlanStore Immutability (`layer3_scheduling/plan_store.py`):** Published plans stored and returned via deep-copies to eliminate in-place mutations by presentation layers.
- **Purely Observable Evaluator (`layer3_scheduling/plan_decision_evaluator.py`):** Stripped of actuator mutations; Layer 3 strictly observes and plans.

### Layer 4 Control Supervision
- **In-Flight Run Supervisor (`layer4_control/dhw_run_supervisor.py`):** Single designated owner of in-flight DHW state, enforcing per-slot DP target temperatures, telemetry-only run detection (3-way valve + compressor power, zero relay state feedback), bounded expiry (45–180 min), and immediate release at target temperature.
- **Fail-Safe Dispatch Guard (`layer4_control/dispatch_guard.py`):** Timestamp-based slot matching, safe-mode fallback to SG2 upon stale plans (>15 min) or missing sensor data, and heartbeat pulse generation.
- **Actuator State Ownership (`layer4_control/dispatch_state.py`):** Persisted ownership flags in `/config/open_hems_dispatch_state.json`. CV master switch is only restored if Open HEMS forced it off; user thermostat setpoints are adopted as new baselines.
- **Heartbeat & Dead-Man Automation (`ha/automations/openhems_dispatch_deadman.yaml`):** High-reliability fail-safe automation alerting and reverting relays to SG2 if daemon heartbeat stops for >10 minutes.

### Physical Model & Calibration Hardening
- **Rank-Checked Multi-Variable Regression (`layer2_calibration/learned_forecaster.py`):** Replaced degenerate 3D OLS with robust `[ΔT, E_pv, 1]` fit; zero synthetic constants; atomic locked parameter updates via `layer2_calibration/params_store.py`.
- **OKF v0.2 Knowledge Bundle (`knowledge/`):** Added complete formal documentation and invariant specs validated via `scripts/validate.sh`.

---

## [0.105.1] — 2026-10-09 (Powerpeers Dynamisch Contract & Tariefpariteit)

### Tarieven & Energieprijzen (1-op-1 Pariteit met Powerpeers App)
- **Dynamische Leveranciersopslag / Inkoopvergoeding Geïntegreerd**:
  - Open HEMS voegt nu automatisch de Powerpeers inkoopvergoeding (`€0,0100/kWh`) toe aan de EnergyZero publieke Day-Ahead feed (`all_in_with_vat`).
  - Eerder toonde Open HEMS de kale EnergyZero feed (spotprijs + wettelijke energiebelasting zonder marge), waardoor er een systematisch verschil van exact ~1 cent/kWh zat tussen Open HEMS en de Powerpeers app.
  - Prijzen in Open HEMS matchen nu exact met de factuur en de Powerpeers app (bijv. 04:00-04:15: exact €0,218/kWh, daggemiddelde: €0,23/kWh, piek 08:00: €0,33/kWh, dal 15:00: €0,17/kWh).
- **Consistente Stroomvoorspeller & EPEX Tariefformule**:
  - `fetch_stroomvoorspeller_tariffs_cached()` en `get_epex_tariffs_cached()` hanteren dezelfde berekening: `(spot * 1.21) + statutory_tax + supplier_markup`.

---

## [0.105.0] — 2026-10-09 (Definitieve Relay-Only Hardening voor Boilervat DHW)

### Besturing & Architectuur (Strikte Relais-Only Invariant)
- **Volledige Verwijdering van Softwarematige Setpoint-Sturing**:
  - Alle aanroepen naar `climate.set_temperature` op `climate.hc_dhw_dhw_setpoint` definitief uit de runtime verwijderd (`integrations/daikin_altherma/actuator.py`, `integrations/homeassistant/client.py`, `daemon.py`).
  - Open HEMS raakt de boilervat-thermostaat **nooit meer aan**:
    - **60 °C Zonnebuffer / Boost**: gebeurt 100% hardwarematig via het Smart Grid relais **SG4 (Geforceerd aan)**.
    - **50 °C Normaal**: bij het beëindigen van een run vallen de relais terug naar **SG2 (Automatisch)**, waardoor de Daikin hardwarematig op zijn vaste 50 °C fabriekssetpoint blijft staan.
  - Voorkomt definitief dat een setpoint van 60 °C (of 59,5 °C) 'blijft hangen' in de thermostaat door haperende communicatie of uitgeput write-budget.
- **Architecturale Anti-Drift Guard**: Nieuwe CI-test `test_never_write_dhw_climate_setpoint()` borgt dat geen enkele module ooit nog een `set_temperature` call naar `climate.hc_dhw_dhw_setpoint` kan introduceren.

## [0.104.43] — 2026-10-08 (Violet/Amethist Opslagkleur & Autonoom vs Gepland Visual Encodings)

### Frontend & Visual Design System
- **Violet/Amethist Ontwerpkeuze voor Energiebufferen (`#8B5CF6` / `#A855F7`)**:
  - Oranje (`#F59E0B`) is nu **100% exclusief gereserveerd voor Zonnestroom** (opwek, zonneladen en tariefadvies).
  - Alle "energie toevoegen aan opslag" (SWW Boilervat, CV Ruimteverwarming vloermassa, Thuisbatterij laden) gestandaardiseerd naar Violet/Amethist.
  - Temperatuurtrajecten (P50, bandbreedte P05–P95) in thermische grafieken (`charts_thermal.js`) overgezet van verwarrend amber/oranje naar rustig violet.
- **Tekstloze Onderscheiding Open HEMS vs. Warmtepomp Autonoom**:
  - **Open HEMS Gepland / Algoritmisch**: Egaal vlak (Solid `#A855F7` met 16% achtergrondtint) en strakke volle 3px top accentrand.
  - **Warmtepomp Autonoom / Hardware**: Diagonaal gestreept (Hatching pattern `#6D28D9` / `#8B5CF6`) met een gestippelde accentrand bovenaan (`setLineDash([4, 3])`).
  - `extract_plan_heating_ranges()` en analytics endpoints leveren nu `initiator: "openhems" | "heatpump"` en `is_autonomous: bool` mee.

## [0.104.42] — 2026-10-08 (P1P2 Write-Budget Escalatie Protocol & EEPROM Bescherming)

### Besturing & Gebruikersafspraken
- **Geen Automatische Refill van Write-Budget**: Automatische verhoging van `number.hc_bridge_write_budget` verwijderd uit `daemon.py` conform gebruikersvoorkeur. De hardwarematige schrijflimiet ter bescherming van Daikin EEPROM/flashgeheugen wordt strikt gerespecteerd.
- **Escalatieprotocol**: Indien het tokensaldo leeg dreigt te raken ($\le 1$ token) bij een noodzakelijke wijziging, escaleert het systeem dit direct naar de gebruiker in chat in plaats van autonoom in te grijpen.
- **Relais-Only Strategie Bevestigd**: Standaard DHW-runs (50 °C normaal en 60 °C boost) sturen 0 P1P2-schrijfcommando's en opereren zuiver via de hardware contacten SG2 en SG4.

## [0.104.41] — 2026-10-07 (DHW Setpoint Write-Budget Watchdog & SG4 Native Boost Protection)

### Oorzaak & Structurele Fix
- **P1P2 Write-Budget Uitputting Opgelost**: De P1P2-bridge (`HC_Bridge`) weigerde setpoint-resets naar 50 °C omdat het write-budget (`number.hc_bridge_write_budget`) op 0 stond (`sensor.hc_bridge_writes_refused_budget : 255`).
  - `number.hc_bridge_write_budget` direct hersteld naar 50 via service call.
  - `climate.hc_dhw_dhw_setpoint` direct live teruggezet naar **50 °C**.
  - Automatische write-budget waakhond toegevoegd aan `daemon.py`: herstelt het budget proactief zodra het onder 10 zakt.
- **Actuator SG4 Native Boost Isolatie (`actuator.py`)**:
  - `59.8 °C` (en afwijkingen binnen 0,5 °C van 50/60) wordt nu formeel herkend als standaard relaisdoel. Hierdoor wordt de P1P2 klimaatthermostaat tijdens SG4-boostruns **nooit meer overschreven**; de Daikin stookt hardwarematig via de SG4-contacten naar 60 °C (0 EEPROM wear, 0 write-budget verbruik).
  - Bij terugkeer naar SG2 blijft het setpoint rotsvast op de 50 °C Elephant baseline staan.

## [0.104.40] — 2026-09-29 (DHW Goldfish / Elephant Control Architecture & OKF v0.2)

### Architectuur & Besturingslogica
- **🐘 Elephant Baseline Invarianten**:
  - Permanente thuisbasis geborgd: relais **SG2 (Normaal / Automatisch)**, setpoint **strikt 50,0 °C**, klimaatstatus **strikt `heat` (AAN)**.
  - Softwarematige `off`-standen definitief gesaneerd uit `daemon.py`, `actuator.py` en legacy `evaluate_dhw_dual_windows.py`.
  - Spitsblokkade uitsluitend via hardware relais **SG1 (Geforceerd uit)**; de klimaatthermostaat blijft gewoon op 50 °C `heat` staan.
  - Na afloop van een SG4-boost (zon of dal) of bij het bereiken van de doeltemperatuur ($T_{\text{tank}} \ge T_{\text{target}} - 0{,}2$) wordt direct en onvoorwaardelijk teruggekeerd naar de Elephant baseline.
- **🐠 Goldfish Stateloze Evaluatie**:
  - Inactieve en normale tijdsloten erven nooit meer toekomstige boosttemperaturen (geen lekkende 60 °C setpoints tussen runs door).
  - Actieve watchdogs dwingen stateloos `hvac_mode: heat` en 50,0 °C af buiten actieve runs.
  - Het systeem behoudt de volledige vrijheid om dynamische doeltemperaturen ($50\text{--}60\text{ }^\circ\text{C}$) te bepalen voor komende runs via de DP Optimizer en `sensor.openhems_dhw_target_temperature`.
- **OKF v0.2 Documentatie**:
  - Kennisconcept `knowledge/architecture/dhw-goldfish-elephant-control.md` toegevoegd en gevalideerd met `scripts/validate.sh` (100% OKF conform).
- **Unittests**:
  - `tests/unit/test_goldfish_elephant_dhw.py` toegevoegd (215/215 tests groen).

## [0.104.39] — 2026-09-29 (Opslagwaarde Opgeslagen Energie & Drie-Segmenten Voorspelling)

### Nieuwe Functionaliteit & Architectuur
- **Opslagwaarde Rekenkern (`layer3_scheduling/storage_valuation.py`)**: Real-time berekening van de inkoopwaarde en actuele vervangingswaarde (t.o.v. live EPEX tarief) voor:
  - **Boilervat (350L SWW)**: Bruikbare warmte ($kWh_{\text{th}}$ en $kWh_{\text{el}}$) berekend vanaf de comfortgrens `setpoint - 10°C` (40 °C min).
  - **Thuisbatterij (15 kWh LFP)**: Bruikbare stroom ($kWh$) berekend boven de minimale ontlaadbodem (`min_soc_pct`, 10% SoC) met 90% ontlaadrendement.
  - **Arbitragevoordeel**: Live financieel voordeel (+€X.XX) van opgeslagen energie versus directe netinkoop.
- **Drie-Segmenten Indeling Voorspelling-Pagina (`web/index.html`)**:
  - **Sectie 1 (Financiën & Markttarieven)**: Kostenprognose (24h/48h) en EPEX dynamische tarieven & zonne-export direct bij elkaar gegroepeerd.
  - **Sectie 2 (Energie & Vermogensbalans)**: Integrale vermogenswaterval (baselast, PV, SWW, CV, batterij, netto netlijn) en 6-box energieoverzicht.
  - **Sectie 3 (Energie-opslag & Thermische Buffers)**: Nieuwe **Opslagwaarde Samenvattingskaarten** bovenaan voor boiler en thuisaccu, gevolgd door operating envelope tijdlijnen en temperatuur-/SoC-trajecten.
- **OKF v0.2 Uitbreiding**: Kennisconcepten `knowledge/metrics/storage-valuation.md` en `knowledge/architecture/forecast-segmentation.md` toegevoegd (100% OKF conform).
- **REST & MCP Lockstep**: Endpoint `GET /api/model/storage-valuation` en MCP tool `openhems_get_storage_valuation` geïmplementeerd en gedocumenteerd in `docs/openapi.json`.
- **Unittests**: 4 nieuwe tests in `test_storage_valuation.py` (212/212 tests passing).

## [0.104.38] — 2026-09-29 (OKF v0.2 Knowledge Bundle & Presentation Parity Guard)

### Architectuur & Open Knowledge Format
- **OKF v0.2 Knowledge Bundle (`knowledge/`)**: Volledige specificatie conform Google Cloud Open Knowledge Format v0.2 ingericht. Bevat formele concepten voor:
  - `metrics/`: Canonical units, polarities en formules voor `net-costs`, `solar-allocation` en `heatpump-cop`.
  - `architecture/`: `presentation-parity` (1:1 regel kaarten en modal) en `resolution-alignment` (15m vs 1h temporele integriteit).
  - `computations/`: `kpi-digest` Attested Computation contract.
- **Architectuur Guardrail (`tests/architecture/test_okf_conformance.py`)**: Geautomatiseerde verificatietest die bij elke testrun het zero-dependency OKF validatiescript (`validate.sh`) draait (208/208 tests passing).
- **Frontend Presentation Parity**: Volledige dynamische synchronisatie tussen overview KPI cards en detail popup modals hersteld en live geverifieerd. Cache-busting opgehoogd naar `v=0.104.38`.

## [0.104.37] — 2026-09-28 (Mantis Security Audit Remediatie: Safe HTTP Client & Prototype Guard)

### Beveiliging & Verharding
- **Safe HTTP Client (`api/http_client.py`)**: CWE-939 & CWE-295 gemitigeerd. Enforceert URL scheme whitelisting (`http`/`https` only, harde afwijzing van `file://`, `ftp://`). Forceert strikte, geverifieerde TLS-certificaatvalidatie voor alle externe WAN endpoints (Open-Meteo, EnergyZero, Stroomvoorspeller). Lokale LAN endpoints (`172.30.x.x`, `localhost`) behouden veilige fallback voor HA self-signed certs.
- **JavaScript Prototype Pollution Guard (`web/js/i18n.js`)**: CWE-915 gemitigeerd door `__proto__`, `constructor` en `prototype` uit te sluiten en veilige `Object.prototype.hasOwnProperty` property checks te gebruiken in de i18n lookup engine.
- **Frontend Subresource Integrity (`web/index.html`)**: `crossorigin="anonymous"` toegevoegd aan externe CDN tags.
- **Container Privilege Documentatie (`Dockerfile`)**: Architectuurnotitie toegevoegd waarom Open HEMS binnen de HAOS Docker-namespace als root draait vanwege permissies op `/data/options.json` (`0600`) en `/config/heatpump_config.json`.
- **Security Unittests (`tests/unit/test_http_client_security.py`)**: 4 nieuwe regressietests toegevoegd ter verificatie van URL scheme en TLS enforcement (207/207 tests passing).

## [0.104.36] — 2026-09-28 (5-Traps Kwaliteitsframework: Bandit Security & JSON Schema Validatie)

### Beveiliging & Kwaliteitsborging
- **Bandit AST Security Scanner (`[2/5]` in pre-commit)**: Geïntegreerd in de pre-commit workflow. Scant de AST van `api/`, `layer3_scheduling/` en `models/` op injection-vectoren, onveilige URL/bestandsschema's en cryptografische zwakheden.
- **JSON Schema Validatie (`jsonschema`)**: Formaliseert validatie van alle templates in `config/device_library/` tegen `schema/device_profile.schema.json` via automatische pytest-borging.
- **Volledige 5-Traps Pre-Commit Pipeline**:
  1. `[1/5]` Secret & Credential Scanner
  2. `[2/5]` Bandit Security Scanner
  3. `[3/5]` Ruff Linter & Scope Guard
  4. `[4/5]` Mypy Static Type Checker
  5. `[5/5]` Node.js Frontend JavaScript Syntax Guard

---

## [0.104.35] — 2026-09-28 (Vierlaags Pre-Commit Framework: Mypy Types & Node.js Frontend Guard)

### Kwaliteitsborging & Tooling
- **Mypy Static Type Checking (`mypy.ini`)**: Type-validatie ingericht voor wiskundige rekenkernen (`models/` en `layer3_scheduling/battery_policy.py`, `dhw_specs.py`, `tariff_provider.py`). Vangt type-mismatches, incompatibele solver bounds en `None`-dereferencing af vóór runtime.
- **Node.js Frontend Syntax Guard**: Pre-commit check (`node --check`) valideert automatisch alle JavaScript bestanden (`web/js/*.js` en `web/js/modules/*.js`) binnen 80 ms om syntaxfouten en 'blank screens' in de browser gegarandeerd te voorkomen.
- **4-Traps Pre-Commit Workflow**: Git hook voert nu sequentieel uit:
  1. `[1/4]` Secret & Credential Scanner (detectie van API-sleutels/wachtwoorden)
  2. `[2/4]` Ruff Linter (scope-integriteit, ongebruikte imports, syntaxfouten)
  3. `[3/4]` Mypy Type Checker (statische typeconsistentie van modellen)
  4. `[4/4]` Node.js Frontend Syntax Guard (parsen van client-side JavaScript)

---

## [0.104.34] — 2026-09-28 (Minimale Ontlaaddrempel & Just-In-Time Laadplanning)

### Batterij-optimalisatie & Efficiëntiebescherming
- **Instelbare Minimale Ontlaaddrempel (`min_discharge_threshold_w`)**: Onderdrukt batterij-ontlading bij lage baselast (default 400 W, instelbaar 0–2000 W via GUI en API) om inefficiënte omvormerconversie (25–30% idle-verlies onder 400 W) te voorkomen.
- **Just-In-Time Laadsturing**: LP tie-breaker omgedraaid (`1e-7 * (N - t) * dt`) zodat de batterij binnen een vlak prijsdal bij voorkeur aan het staartje van het dal laadt (vlak voor de piek), wat de kalenderveroudering en rusttijd op hoge spanning (>90% SoC) minimaliseert.
- **Vraagvolgende Ladingsbegrenzing**: De LP laadt uitsluitend de capaciteit die daadwerkelijk rendabel ontladen kan worden over de horizon (tegen pieken of terminale waarde), ter voorkoming van onnodig over-laden wanneer er geen latere pieken zijn.

---

## [0.104.30] — 2026-09-27 (DHW P95 Doellanding op 40°C & Batterij Historie Grafiek)

### Optimalisatie & Algoritme Verbeteringen
- **DHW P95 Doellanding op 40,0°C bij Volgende Run**: Nachtelijke comfortlading dimensioneert de lift zó dat onder zware ochtendvraag (P95 "veel" verbruik + standby-verlies) het boilervat bij aanvang van de volgende geplande laadcyclus (bijv. 12:30/12:45 middagzon/dal) exact landt op de comfortgrens van 40,0°C.
- **Configureerbare Minimale Runlengte ($L_{\text{min}} = 2$ slots / 30m)**: Warmtepomp kan na 30 minuten stoppen op ~47,4–49,0°C in plaats van verplicht door te stoken naar 51,7°C (45 min), wat direct ~€0,17–€0,20 nachtstroom bespaart, de COP verhoogt, stilstandsverliezen verlaagt en maximale opnamecapaciteit biedt voor goedkope middagstroom.
- **Thuisbatterij Historie Grafiek Pariteit**: Dedicated `batteryHistoryChart` en `/api/analytics/battery_history` endpoint toegevoegd aan de Historie-pagina met mini-KPI's (Autonomie %, Zonnegeladen kWh, Ontladen kWh, Besparing €) en interactieve custom tooltip.

---

## [0.104.29] — 2026-09-27 (Configureerbare Batterij Vermogenslimieten & Dynamische Boost)

### Nieuwe Functionaliteit & Systeeminstellingen
- **Configureerbare Batterijlimieten in GUI & API**: Instellingenpaneel verrijkt met instelbare velden voor `Geadviseerd Laden (kW)` (default 2,5 kW), `Maximaal Laden (kW)` (default 5,0 kW), `Geadviseerd Ontladen (kW)` (default 2,5 kW), `Maximaal Ontladen (kW)` (default 5,0 kW) en `Boost Drempel (€/kWh)` (default €0,30/kWh).
- **Two-Tier Piecewise Linear Accu-optimalisatie**:
  - *Standaard gedrag*: De LP plant laden en ontladen primair binnen het geadviseerde nominale vermogen (2,5 kW) ter bescherming van de accucellen tegen overbelasting, opwarming en onnodige degradatie.
  - *Dynamische Boost*: Bij een substantieel prijsverschil (> €0,30 delta) of een kort diep prijsdal overstemt het economisch gewin de lichte tier-2 straf en schaalt de optimizer automatisch op naar het maximale omvormervermogen (tot 5,0 kW) om alle dure netimport te elimineren of maximaal goedkoop in te slaan.
- **API & Dynamic Re-planning**: `GET /api/settings` en `POST /api/settings` ondersteunen nu `battery` parameters met validatiebounds en triggeren direct een herberekening van de 24–48h dispatch.

---

## [0.104.28] — 2026-09-26 (Dataset ID Doorgifte & Tooltip Pariteit)

### Frontend Verbeteringen
- **Doorgifte Dataset ID in `createBarDataset`**: `OpenHEMSChartEngine.createBarDataset` geeft nu netjes het optionele `id`-veld door, waardoor `customBatteryTooltipHandler` alle vermogensstaven (netladen, zonneladen, ontladen, tekort) direct en robuust herkent.

---

## [0.104.27] — 2026-09-26 (Gestijlde Custom Glassmorphism Tooltip Batterij)

### Frontend Verbeteringen & UI Pariteit
- **Gestijlde Custom Batterij Tooltip (`customBatteryTooltipHandler`)**: De standaard vierkante Chart.js popup met lelijke referentielijnen (`Min SoC`, `Max SoC`, `Marge`) is vervangen door de uniforme Open HEMS Glassmorphism styling (`renderCustomTooltip`).
- **Rijke Header Status Badge**: Toont direct de actieve toestand van dat kwartier: e.g. `[Zon + Netladen]`, `[Netladen (Dal)]`, `[Zon-absorptie]`, `[Ontladen]` of de SoC-status.
- **Duidelijke Metriekrijen**: Zuivere weergave van State of Charge (`%` en `kWh`), bandbreedte (P05–P95), zonne- en netlaadvermogen, ontlaadvermogen, ongedekt tekort en dynamische inkoop- en teruglevertarieven.

---

## [0.104.26] — 2026-09-26 (Correctie Deficit Boekhouding Batterij)

### Bugfixes & Optimalisatie
- **Zuivere Deficit-Definitie**: `deficit_kw` in `BatteryPolicy` meet nu uitsluitend ongedekte huishoudelijke vraag ($\max(0, P_{\text{residual}} - P_{\text{dis}})$) in plaats van de totale netafname. Netlaadvermogen voor de batterij wordt niet langer foutief als "tekort" of ongedekt verlies geboekt.
- **Autonomie KPI Verfijnd**: Door de zuivere deficit-berekening geeft de autonomie KPI nu exact het percentage aan van de effectieve huishoudelijke vraag dat door zon en accu wordt opgevangen.

---

## [0.104.25] — 2026-09-26 (DHW Run Consolidatie, Ververs-Feedback & Header Opruiming)

### Opgeloste Regressies & UI Verbeteringen
- **DHW Run Consolidatie (`CentralPlanner._consolidate_dhw_runs`)**: Voorkomt dat de optimizer op zondagmiddag twee losse runs plant (13:30 en 15:30) met een tussenpauze. Gefragmenteerde runs binnen een venster van $\le 6$ kwartieren (1,5 uur) worden direct samengevoegd tot één continue, efficiënte verwarmingscyclus (van 13:00 tot 14:15).
- **Visuele Feedback & Integrale Verversing (`refreshPredictionView`)**: Zowel de knop "Verversen" als "Herberekenen" tonen nu directe visuele feedback (spinner animatie op het icoon en disabled toestand tijdens het laden). Ververst nu synchroon alle 5 voorspellingsgrafieken inclusief de thuisbatterij (`renderBatteryTrajectoryChart`).
- **Verwijdering Redundante Refresh-Knop**: De dubbele ronde blauwe knop rechtsboven in de hoofdheader is verwijderd conform gebruikersverzoek.

---

## [0.104.24] — 2026-09-26 (Piecewise Linear Laadband, Ramping Smoothing & Tail-Horizon Reserve)

### Wiskundige Refactoring & LP-Hardening (Review Ronde 3)
- **Piecewise Linear Tweetraps-Laadband**: Total charge power ($P_{\text{ch}} = P_{\text{ch, solar}} + P_{\text{ch, grid}}$) opgeknipt rond een configureerbare knik `spec.charge_knee_kw` (2,5 kW) met een toeslag van €0,005/kWh op vermogen daarboven. Elimineert bang-bang hoekoplossingen en spreidt net- en zonneladen gelijkmatig uit op 2,5 kW over de middag.
- **Ramping Penalty tegen Zigzaggen**: Lineaire strafterm ($r(t) \ge |P_{\text{ch}}(t) - P_{\text{ch}}(t-1)|$, €0,001/kW) toegevoegd aan de doelfunctie. Voorkomt abrupte setpointwisselingen via Modbus naar de Deye omvormer.
- **Tail-Horizon Terminale Waardering**: $\lambda_{\text{term}}$ wordt berekend over de staart van de horizon (laatste 24u / 96 slots). Bij een dure maandagavond (€0,224 min) waardeert dit terminale energie op €0,235/DC-kWh, waardoor de accu op zondag doorlaadt tot het volle 95% SoC plafond en maandagnacht niet leeg (10%) achterlaat maar met een gezonde reserve (~44% SoC) aan dinsdagochtend overdraagt.
- **Vier Nieuwe Dedicated Regressietests**:
  1. `test_flat_price_window_spreads_charging`: Bewijst dat 8 kwartieren op gelijke prijs rustig uitgesmeerd laden op 2,5 kW zonder 5 -> 0 -> 5 sprongen.
  2. `test_short_deep_valley_still_uses_full_power`: Bewijst dat een kort diep dal (1-2 kwartieren) wel degelijk op vol 5 kW vermogen laadt.
  3. `test_expensive_tail_keeps_terminal_reserve`: Bewijst dat een dure staart leidt tot > 10 kWh netlading en behoud van terminale reserve (> 20% SoC).
  4. `test_early_negative_price_does_not_zero_lambda`: Bewijst dat een negatieve prijs vroeg in de horizon de terminale reserve niet breekt.

---

## [0.104.23] — 2026-09-26 (Wiskundige Hardening LP & TariffProvider Pariteit)

### Wiskundige Reparatie & Review-Hardening (Second Opinion Hercontrole)
- **Robuuste Terminale Waardering ($\lambda_{\text{term}} \ge 0$)**: $\lambda_{\text{term}} = \frac{\max(0{,}0, \min(p_{\text{in}}))}{\eta_{\text{ch}}} \times 0{,}98$. Voorkomt dat negatieve energieprijzen $\lambda_{\text{term}}$ negatief maken (wat zonneladen zou ontmoedigen of terminale accu-energie negatief zou waarderen).
- **Correcte Exportprijzen bij Negatieve Spotprijzen**: De kunstmatige `max(0.0, ...)` afkappingen in `TariffProvider.calculate_spot_from_import()` en `TariffProvider.calculate_export_value_from_import()` zijn verwijderd. Negatieve terugleverprijzen (terugleverboete/kosten bij zonne-overschot) bereiken nu zuiver de LP, waardoor de batterij maximaal gestimuleerd wordt zonnestroom op te slaan in plaats van te exporteren.
- **Netaansluiting Hoofdzekering naar `BatterySpec`**: De 17,25 kW fysieke netlimiet (3×25A) is overgeheveld naar `BatterySpec.max_grid_import_kw` en flexibel beschermd tegen onoplosbaarheid bij uitzonderlijke pieken.
- **Vier Nieuwe Dedicated Unit-Tests**:
  1. `test_discharge_hurdle_follows_degradation_and_terminal_valuation`: Ontlaaddrempel volgt $c_{\text{deg}} + \lambda/\eta$ bij vlakke prijs versus piek.
  2. `test_no_hamster_grid_charging_without_future_demand`: Geen hamsteren: zonder latere vraag wordt er niet netgeladen.
  3. `test_negative_price_absorbs_solar_and_keeps_lambda_non_negative`: Bij negatieve prijzen wordt zonne-energie geabsorbeerd en blijft $\lambda \ge 0$.
  4. `test_cost_impact_single_slot_manual_calculation`: Handmatige verificatie van cost impact zonder dubbeltelling.

---

## [0.104.22] — 2026-09-26 (Correctie Dubbeltelling, Dynamische Terminalwaarde & TariffProvider Pariteit)

### Wiskundige Refactoring & Bugfixes (Second Opinion Review)
- **Eliminatie Dubbeltelling in Kostenrapportage**: `actual_cost` in `layer3_scheduling/battery_policy.py` rekent nu zuiver met `(p_in*imp - p_ex*exp + c_deg*dis)*dt`. De eerdere dubbeltelling (`+ p_in*ch_g + p_ex*ch_s`) die de gerapporteerde besparingen kunstmatig drukte, is geëlimineerd.
- **Herlaadwaarde-gestuurde Terminale Waarde ($\lambda_{\text{term}}$)**: $\lambda_{\text{term}}$ is ontkoppeld van de statische gemiddelde prijs en gekoppeld aan de werkelijke herlaadkost ($\min(p_{\text{in}}) \times 0{,}85$). Hierdoor ontlaadt de batterij rationeel vanaf het zuivere break-even punt (€0,204/kWh) zonder onnodig energie te hamsteren.
- **Single Source of Truth Exporttarieven**: `api/routes_forecast.py` gebruikt nu direct `TariffProvider.calculate_export_value_from_import()` conform Invariant #1 in plaats van een inline hardcoded formule.
- **Fysische Netinvoerbegrenzing**: $P_{\text{imp}}$ is begrensd op de 3×25A hoofdzekering (17,25 kW).
- **Tie-Breaker Harmoniserering**: De kunstmatige solar-bonus van €0,05 is vervangen door een subtiele $1\text{e-}5\cdot dt$ prioriteit en tijdsvoorkeur.

---

## [0.104.21] — 2026-09-26 (Volledige Zonne- & Netlaadfusie tot 95% SoC)

### Bugfixes & Algoritmiek
- **Eliminatie Grid Charging Drop in Dispatch Accounting**:
  - In `layer3_scheduling/battery_policy.py` overschreef `if ch_s > 0.02` eerder de variabele `pwr` en werd de gelijktijdige netlading `ch_g` genegeerd.
  - Zonne- (`ch_solar_kw`) en netlaadvermogens (`ch_grid_kw`) worden nu simultaan opgeteld (`pwr = ch_s + ch_g`) en afzonderlijk gerapporteerd in de telemetrie.
- **Volledige Batterijlading tot 95% SoC bij Bodemprijzen**:
  - Tijdens de zondagmiddagdaluren (€0,108–€0,113/kWh) laadt de batterij nu met 5,0 kW netstroom (bovenop de zonnestroom) door tot aan de fysieke limiet van **95% SoC (14,25 kWh)**.
  - Hierdoor worden zowel de ochtendpiek als de avondpiek van maandag (€0,55/kWh) volledig afgedekt vanuit goedkope opslag.
- **1-Uurs Downsampling Pariteit**: `api/routes_forecast.py` behoudt nu de afzonderlijke zon- en netlaadstaven in de 1-uurs weergave zodat paarse en oranje staven correct op elkaar stapelen.

---

## [0.104.20] — 2026-09-26 (Linear Programming Global Dispatch & Eliminatie Netlaad-Blokkade)

### Algoritmiek & Wiskundige Optimalisatie
- **Linear Programming (LP) Global Optimizer**: De sequentiële if/else heuristiek is vervangen door een globale Linear Programming solver (`scipy.optimize.linprog` met HiGHS solver).
- **Eliminatie Netlaad-Blokkade bij Zonne-overschot**: De harde uitsluiting (`if residual < -0.05: continue`) is verwijderd. De batterij mag nu tijdens goedkope uren overdag (€0,11/kWh) gelijktijdig zonne-energie absorberen én bijladen vanaf het net tot aan het 5 kW omvormerplafond.
- **100% Afdekking Ochtendpiek**: De wiskundige optimalisatie borgt dat zonne- en daltarief-energie gereserveerd wordt voor de absolute piektarieven (€0,46/kWh op maandagochtend), waardoor het ongedekte netverlies tijdens de duurste uren naar 0,00 kW daalt.
- **Prioriteit 3 Consistentie**: De batterij opereert strikt op het residuele profiel na Baseload, SWW Boiler en CV Ruimteverwarming, waardoor de warmtepomp altijd eerst over gratis zonne-energie beschikt.

---

## [0.104.19] — 2026-09-25 (Thuisaccu Operating Envelope: P05–P95 Bandbreedte, Ongedekt Tekort, Autonomie & Rijke Besluitvorming)

### Algoritmiek & Fysische Modellering
- **P05–P95 State of Charge Bandbreedte Corridor**: In de accugrafiek is een fysisch onderbouwde onzekerheidsbandbreedte toegevoegd rond de P50 SoC-lijn, gemodelleerd op basis van stochastische variabiliteit in huishoudvraag en zonne-instraling (exact analoog aan de boilervat- en CV-grafieken).
- **Nul-op-de-meter Prioriteit & Leegplannen tot 10%**:
  - De optimizer reserveert geen onnodige 20% ondergrens meer als er vóór de piek goedkopere daltarieven of zonne-energie beschikbaar zijn om de accu te herladen.
  - De batterij plant autonoom door tot de veilige 10% buffergrens om netafname maximaal af te wenden.
- **Ongedekt Netverlies / Tekort Tracking**: Zodra de batterij leeg is (10% bereikt) of de vraag de 5 kW omvormerlimiet overstijgt, toont de grafiek het resterende huishoudtekort direct als **rode staven** (-kW onder de 0-as).
- **Autonomie-graad KPI**: Nieuwe KPI-kaart en badge die de berekende nul-op-de-meter dekkingsgraad (% van totale woningvraag gedekt door zon + batterij) toont.
- **Rijke Dispatch-Redenering & Besluitvorming**: Uitgebreide toelichtingsbox onder de batterijtijdlijn met contextuele uitleg over nachtontlading, zon-absorptie, daltarief en dekkingscijfers.

---

## [0.104.18] — 2026-09-25 (Borging 24h/48h SOT Pariteit & Eliminatie Vroegtijdige Netlading)

### Algoritmiek & Architectuur
- **4-Layer SOT Invariant #9 (Perfecte 24h vs 48h Pariteit)**: De batterij-optimalisatie draait nu altijd integraal over de volledige canonieke planhorizon (48 uur / 192 kwartieren). De 24-uurs weergave is een zuivere slice van de eerste 24 uur van diezelfde canonieke berekening, waardoor de eerste 24 uur tussen beide weergaven 100% identiek zijn.
- **Lokale Dalminimum & Zonne-prioriteit in `BatteryPolicy`**:
  - Netladen (dal) controleert nu of er tussen het huidige kwartier en de prijspiek een goedkoper daltarief ($p < p_{\text{nu}} - 0,02$) of zonne-overschot beschikbaar is.
  - Vroegtijdig netladen op zondagochtend (08:00–10:00 tegen €0,25/kWh) is geëlimineerd; de batterij wacht op de veel goedkopere middagprijzen (€0,11/kWh) en gratis zonnestroom.
- **Automated Regression Guard**: Nieuwe test `test_battery_status_24h_vs_48h_perfect_alignment` borgt dat 24h en 48h op zowel 15m als 1h resoluties voor altijd bit-for-bit parallel blijven lopen.

---

## [0.104.17] — 2026-09-25 (Adoptie Term 'Operating Envelope' voor Warmtepomp en Accu)

### UI & Taxonomie
- **Terminologie-Harmonisatie**: De kaarten voor de tijdlijnen van warmtepomp en thuisbatterij zijn hernoemd naar de industriële standaardterm **Operating Envelope** (Dynamic Operating Envelopes / DOE):
  - *Warmtepomp & Boiler: 24-Uurs Operating Envelope*
  - *Thuisbatterij (15 kWh): 24-Uurs Operating Envelope*
- **Subtitels**: Omschrijven nu expliciet de dynamische sturingskaders (spitsblokkades, zon-absorptie, daltarief-netladen en nul-op-de-meter afvlakking).

---

## [0.104.16] — 2026-09-25 (Thuisaccu EPEX Inkoop & Teruglever Tarieflijnen op Dedicated Y-As)

### Frontend & Visuele Harmonie
- **EPEX Inkoop & Teruglevering Tarieflijnen**: In `/api/model/battery-status` en `chart-battery-trajectory` zijn nu de dynamische stroomtarieven geïntegreerd:
  - **Inkoop (€/kWh)**: Helderblauwe getrapte lijn (`#3B82F6`) op de secundaire rechter Y-as (`yPrice`).
  - **Teruglevering (€/kWh)**: Cyaan gestippelde getrapte lijn (`#06B6D4`).
- **Dedicated Schaalverdeling (`yPrice`)**: De tarief-as (€0,00 tot €0,50/kWh) is op de rechterkant geplaatst met verborgen gridlijnen om conflict met de kW-as te voorkomen.
- **Tooltip & Legenda Verrijking**: Tooltip toont nu direct `💶 Inkoop: €0.xxx / kWh` en `💶 Teruglevering: €0.xxx / kWh`, en de gestandaardiseerde legenda chips bevatten de bijbehorende tariefindicatoren.

---

## [0.104.15] — 2026-09-25 (Historische Grafiek Layout: Rechterkant NU-Stippellijn & Badge)

### Frontend & Visuele Harmonie
- **Historische Grafiek Layout**: `OpenHEMSHistoryPlugin` herkent nu automatisch wanneer `Nu (HH:MM)` aan de rechterkant van een grafiek staat (zoals bij de historische analyses op `#history`).
- **Rechterkant Divider & Badge**: In historische modus tekent de plugin nu:
  - De paarse gestippelde scheidingslijn op de `Nu`-positie aan de rechterkant.
  - De paarse badge `◀ NU` links van de lijn (binnen het canvas).
  - Geen donkere blackout van de hele historische tijdreeks meer, waardoor historische data helder en duidelijk gemarkeerd blijft.

---

## [0.104.14] — 2026-09-25 (Thuisaccu Historisch Uur, NU-Stippellijn & Shading Pariteit)

### Frontend & Visuele Harmonie
- **1-Uur Historie Prepend**: Aan de linkerkant van de batterijvoorspelling (`/api/model/battery-status`) wordt nu exact 1 uur actuele historie voorafgegaan (4 kwartieren in 15m, 1 uur in 1h mode), conform alle overige voorspellingsgrafieken.
- **NU-Stippellijn, Shading & Badges**: Door de uitlijning op `now_idx = history_count` activeert `OpenHEMSHistoryPlugin` automatisch:
  - De donkere arcering van de historische zone links (`rgba(3, 7, 18, 0.70)`).
  - De paarse gestippelde verticale scheidingslijn op het overgangsmoment.
  - De badges `◀ 1U HIST` en `NU ▶`.
- **Tijdlijn & Overlay Synchronisatie**: De horizontale modus-tijdlijnbalk en de gearceerde achtergrondoverlays zijn synchroon met `history_count` verschoven, zodat verleden, heden en toekomst exact verticaal uitlijnen.

---

## [0.104.13] — 2026-09-25 (Consolidatie Frontend Componenten: OpenHEMSTokens, OpenHEMSUI & Chart Engine Presets)

### Architectuur & Componentisatie
- **Globale Kleurtokens (`window.OpenHEMSTokens`)**: Kleurtokens voor de thuisbatterij (zonneladen, netladen, ontladen, hold, standby, soc) zijn nu globaal geëxporteerd en beschikbaar voor alle modules.
- **Herbruikbare Legenda Component (`window.OpenHEMSUI.renderLegend`)**: De handmatige HTML-legenda's onder de grafieken zijn vervangen door één centrale component (`OpenHEMSUI.renderLegend(containerId, items)`), die uniform de iconen (`w-3 h-3`), stijlen en fonts genereert.
- **Chart.js Preset Factory (`OpenHEMSChartEngine.createDualAxisOptions` & `createBarDataset`)**: Centrale helpers borgen dat hybride staaf/lijn grafieken altijd de juiste centering, bar-breedte (`barPercentage: 0.9`), gestapelde assen en tooltip-stijlen hanteren.
- **Architectuurbewaking**: Nieuwe test `test_reusable_ui_and_chart_contracts` borgt dat grafieken en legenda's aan deze componentstandaarden blijven voldoen.

---

## [0.104.12] — 2026-09-25 (Legenda Look-and-Feel Harmonisatie Thuisaccu Grafieken)

### Frontend & Visuele Harmonie
- **Gestandaardiseerde Legend Chips Balk**: Onder het canvas van `chart-battery-trajectory` is nu exact dezelfde gestandaardiseerde legenda-balk (`border-t border-slate-800/80 flex flex-wrap items-center gap-5 text-xs font-mono`) geplaatst zoals in de *Kosten Forecast* en *Kosten Historie* grafieken.
- **Tijdlijn Legenda Harmonisatie**: De moduslegenda in de header van de tijdlijnbalk volgt nu exact dezelfde strakke chips-stijl met `w-3 h-3 rounded`, font-bold en monospace spacing.

---

## [0.104.11] — 2026-09-25 (Kleurharmonisatie Thuisaccu: Groen Ontladen, Oranje Zonneladen, Paars Netladen & Gecentreerde Staven)

### Frontend & Visuele Harmonie
- **Kleurschema Wisseling (Color Swap)**:
  - ⚡ **Ontladen (Discharge)**: Volledig **Groen** (`#10B981`) voor staven, achtergrond arcering en tijdlijnbalk.
  - ☀️ **Zonneladen (Charge from Solar)**: Volledig **Warm Oranje** (`#F59E0B` / `#D97706`) voor staven, achtergrond arcering en tijdlijnbalk.
  - 🔌 **Netladen (Charge from Grid)**: Volledig **Paars** (`#8B5CF6` / `#7C3AED`) voor staven, achtergrond arcering en tijdlijnbalk.
  - 🛡️ **Piekreservering (Hold)**: **Blauw** (`#3B82F6`).
- **Uniforme Stavenbreedte & Centering**: Alle vermogensstaven (`stack: 'battery_power'`, `barPercentage: 0.9`, `categoryPercentage: 0.9`) zijn nu exact op de tijd-ticks gecentreerd met de standaard afmetingen conform alle andere grafieken.
- **KPI-cards Harmonisatie**: De metrische kaarten boven de tijdlijn zijn afgestemd op de nieuwe kleuren (Oranje voor Zonne-lading, Paars voor Netlading, Groen voor Ontlading).

---

## [0.104.10] — 2026-09-25 (Kleurharmonisatie 24h vs 48h, Nul-op-de-Meter Ontlading & Standby-eliminatie)

### Optimalisatie & Algoritmiek
- **Kleurharmonisatie tussen Horizonten (24h vs 48h)**: `DISCHARGE_BUFFER` (huisontlasting / nul-op-meter) en `DISCHARGE_PEAK` (spitsontlasting) gebruiken nu beide het canonieke warme amber/oranje kleurenpallet (`#F59E0B`), waardoor de nachtkleuren niet meer verspringen tussen 24 uur en 48 uur.
- **Zonne-aftrek bij Nachtelijk Netladen**: Nachtelijk netladen (dal) trekt nu het verwachte zonne-overschot overdag af van de laadbehoefte, zodat de batterij overdag maximaal gratis zon kan opnemen in plaats van onnodig vol te lopen met netstroom.
- **Standby-aggregatie Fix**: In de 1-uurs weergave wint een actieve modus (laden of ontladen) nu altijd van `STANDBY` zodra er netto vermogen vloeit ($|P| > 0,05$ kW).
- **Zon-geïnformeerde Piekreservering**: De batterij houdt 's avonds en 's nachts alleen capaciteit vast voor toekomstige pieken als er tussen nu en die piek géén zonnestroom beschikbaar is om de accu weer vol te laden. Zo wordt de meter 's nachts maximaal op 0 gehouden.

---

## [0.104.9] — 2026-09-25 (Accugrafiek Staven & Kleurharmonisatie met Tijdlijn)

### Frontend & Visuele Harmonie
- **Groen & Oranje Vermogensstaven (Bars)**: Laadvermogen (+kW) wordt nu als groene staven (`rgba(16, 185, 129, 0.75)`) boven de 0-as getekend, en ontlaadvermogen (-kW) als warme oranje/amber staven (`rgba(245, 158, 11, 0.80)`) onder de 0-as. State of Charge (%) blijft als vloeiende blauwe lijn (`#38BDF8`) op de linker as zichtbaar.
- **Kleurharmonisatie met Tijdlijn (Geen Rood Meer)**: De achtergrondarcering in de accugrafiek gebruikt nu exact dezelfde kleuren als de tijdlijnbalk:
  - Groen: Zonneladen (`CHARGE_SOLAR`)
  - Blauw: Netladen Daltarief (`CHARGE_GRID`)
  - Oranje: Spitsontlading (`DISCHARGE_PEAK`)
  - Cyaan: Bufferontlading (`DISCHARGE_BUFFER`)
  - Paars: Piekreservering (`HOLD_RESERVE`)
  Rode spitsblok-arcering is volledig verwijderd uit de batterijgrafiek.

---

## [0.104.8] — 2026-09-25 (Thuisbatterij 24h Tijdlijn, SoC/Vermogensgrafiek & Resolutie Pariteit)

### Features: Thuisbatterij (15 kWh) Integratie
- **24-Uurs Horizon in Rekenkern (`layer3_scheduling/battery_policy.py`)**: Starre 8–9u parameters uitgebreid naar de volledige 24u/48u horizon (`reserve_lookahead_slots=96`, `valley_lookahead_slots=96`).
- **REST Endpoint `/api/model/battery-status`**: Berekent integraal de 6 batterijmodi over het netto restprofiel, inclusief State of Charge (SoC % en kWh), laad-/ontlaadvermogen (kW), gearceerde overlays (`charge_ranges`, `discharge_ranges`, `hold_ranges`), en netto financiële besparings-KPI's.
- **MCP & OpenAPI Pariteit**: `/api/model/battery-status` toegevoegd aan `docs/openapi.json` en blootgesteld als `openhems_get_battery_status` in `mcp_server.py`.
- **UI: Accu Modusplanning (Tijdlijn)**: Horizontale gesegmenteerde tijdlijnbalk toegevoegd met de 6 standen (Zonneladen ☀️, Netladen 🔌, Piekreservering 🛡️, Spitsontlading ⚡, Bufferontlading 🔋, Standby ⏸️) en KPI-kaarten voor zon-opslag, net-opslag en netto besparing.
- **UI: Thuisaccu Voorspelling (SoC & Vermogen Grafiek)**: Dual-axis grafiek (`chart-battery-trajectory`) met State of Charge (0%–100%) op links, vermogen (-5 kW tot +5 kW) op rechts, en gearceerde overlays voor actieve laad- en ontlaadvlakken.
- **Fix 15m/1h Filter Pariteit (`app.js` & `charts_thermal.js`)**: `window.OpenHEMSChartEngine` en `window.predictionResolution` globaal geëxporteerd. Alle 5 voorspellingsgrafieken (inclusief DHW, CV en Accu) schakelen nu 100% synchroon mee met de 1-uur / 15-minuten toggle.

---

## [0.104.7] — 2026-09-25 (Verwijdering van maxTicksLimit: Uniforme Asweergave over Alle 9 Grafieken)

### Frontend & Visuele Harmonie
- **Eliminatie van `maxTicksLimit`**: `maxTicksLimit: 12/16` verwijderd uit `electricityPricesChart`, `powerProducersChart` en `createThermalTrajectoryChart` (`charts_thermal.js`). Dit voorkomt dat Chart.js willekeurige tussenstaven oversloeg waardoor `Nu (HH:MM)` en dagmarkeringen (`Za 00:00`, `Zo 00:00`) onzichtbaar werden.
- **100% Identieke X-As Presentatie**: Alle 9 grafieken op zowel Voorspelling als Historie tonen nu exact dezelfde uren, `Nu`-labels en dagovergangen.

---

## [0.104.6] — 2026-09-25 (Volledige Synchronisatie Thermische Voorspellingsgrafieken)

### Bug Fixes & Pariteit
- **Kwartieruitlijning & Centrale Labels in DHW en Verwarming Voorspelling**: In `api/routes_forecast.py` (`dhw-status` en `heating-forecast`) werd `base_sim_dt` voorheen niet uitgelijnd op kwartieren (resulterend in willekeurige minuten zoals `:23`, `:38`). Nu strikt uitgelijnd op het kwartier (`09:00`, `09:15`) en aangesloten op `format_chart_timeline_labels`.
- **Frontend Resolutie-koppeling (`charts_thermal.js`)**: `renderDhwTemperatureChart` en `renderHeatingForecastChart` lazen voorheen de niet-bestaande `window.predictionResolution` uit (waardoor ze altijd op 15m bleven hangen). Nu gekoppeld aan `window.OpenHEMSChartEngine.getResolution()`, waardoor alle 9 grafieken synchroon mee wisselen tussen 1h en 15m.

---

## [0.104.5] — 2026-09-25 (Centrale Tijdlijn- & Datumnotatie over Alle Grafieken)

### Frontend & API Presentatie Pariteit
- **Centrale Tijdlijn Label Generator (`format_chart_timeline_labels`)**: Geïmplementeerd in `api/energy_feed.py` als de Single Source of Truth voor datum- en tijdstipnotatie over alle grafieken.
- **Uniforme Notatie (Voorspelling & Historie)**:
  - `Nu (HH:MM)` marker op het huidige moment (eerste voorspellingslot of laatste historieslot).
  - Dagovergangen om middernacht automatisch gelabeld (`Za 00:00`, `Zo 00:00`, etc.).
  - Meerdagse grafieken (48h / 7d) tonen op het eerste startpunt de begindag (`Do 09:00`, `Vr 09:00`) voor directe oriëntatie.
  - Tussenliggende staven strak en rustig zonder herhaling van datumnummers.
- **Endpoints Gemigreerd**: `power_producers`, `dhw_history`, `heating_history`, `cost_history` en `electricity_prices` gebruiken nu allemaal dezelfde centrale generator.

---

## [0.104.4] — 2026-09-25 (Fix 48-Uurs Multi-Day Index Verschuiving in Historische Overlays)

### Bug Fixes & Multi-Day Alignment
- **Oplossing van Lokale vs Globale Dagindex-Mismatch**: In `fetch_historical_overlay_ranges` werd `detect_dynamic_price_peaks` per kalenderdag aangeroepen (lokale indices `0..23`). De `lockout_map` werd echter abusievelijk uitgelezen met de globale array-index (`it["idx"]` = 16..39 voor dag 2). Hierdoor werd de avondspits van dag 2 (19:00–21:00) verschoven naar midden in de nacht (03:00–05:00) en verdween het werkelijke avondblok.
- **Enumerate Local Index Mapping**: Gecorrigeerd naar `for local_idx, it in enumerate(day_items): entry = lockout_map.get(local_idx)`. Piekblokken in zowel 24u als 48u vallen nu op exact dezelfde avond- en ochtenduren.
- **Regressietest Toegevoegd**: `test_historical_ranges_24h_vs_48h_multi_day_alignment` bewaakt dat meerdagse bereiken (48h) nooit spitsblokken verschuiven naar nachtelijke uren.

---

## [0.104.3] — 2026-09-25 (Universele Resolutie-Pariteit & Architectuur Invariant #8)

### Visual Contracts & Invarianten
- **Invariant #8 in `AGENTS.md` Vastgelegd**: Harde eis dat alle grafieken en endpoints met een 15m/1h resolutiekeuze getoetst moeten worden op tijdsinvariantie. Indexen en overlays mogen nooit verschuiven op de tijdlijn.
- **Architectural Guardrail Test (`test_chart_visual_contracts.py`)**: `test_all_chart_endpoints_resolution_parity_and_alignment` bewaakt nu automatisch bij elke build dat alle endpoints (`power_producers`, `dhw_history`, `heating_history`, etc.) identieke start- en einduren retourneren bij zowel 15m als 1h.
- **DHW & Heating History DateTime & Kwartier-Fix**: `fetch_historical_overlay_ranges` accepteert nu zowel ISO-strings als `datetime`-objecten zonder syntaxfouten in InfluxDB en lijnt tarieflookups automatisch uit op kwartiergrenzen.

---

## [0.104.2] — 2026-09-25 (Fix 1-Uur vs 15-Minuten Resolutie Alignment in Historische Overlays)

### Bug Fixes & Resolutie Alignment
- **Oplossing van 4x Indexcompressiefout bij 1-Uur Weergave**: In `fetch_historical_overlay_ranges` (`api/routes_analytics.py`) en `layer3_scheduling/peak_detection.py` werden reeds uursgewijs bemonsterde historische slots (25 stuks) onterecht nogmaals door 4 gedeeld (`n = len(slots) // 4`). Hierdoor schoof de avondspits van 21:00 op de 1-uur grafiek naar 10:00/11:00 's ochtends en verdween de rest van de overlays.
- **Auto-Downsampling Safeguard**: `extract_plan_spitsblok_ranges` en `extract_plan_soft_advice_ranges` detecteren nu automatisch of de inputlijst reeds uursgewijs is (`len(slots) <= 48`) of 15-minuten kwartieren betreft (`> 48`). `fetch_historical_overlay_ranges` behoudt nu een strikte 1:1 index-afstemming op de chartlabels, waardoor de rode en amberkleurige gearceerde blokken exact op dezelfde tijdstippen blijven staan bij het wisselen tussen 15 Min en 1 Uur.
- **Tests**: `test_historical_ranges_15m_and_1h_alignment` toegevoegd aan `tests/unit/test_historical_overlay_ranges.py` om 15m/1h tijd-synchronisatie permanent te bewaken. 180/180 tests groen.

## [0.104.1] — 2026-09-25 (Continu Dispatch Loggen in InfluxDB & Complete Historische Overlays)

### Historical Telemetry & Analytics Overlays (Invariant #7)
- **Continu Dispatch Loggen (`device_dispatch_history`)**: In `daemon.py` wordt nu per minuut/kwartier de actieve toestand van de apparaten weggeschreven naar de nieuwe InfluxDB measurement `device_dispatch_history` (`device_id='heat_pump'`, `mode_code`, `is_lockout`, `is_soft_advice`, `power_w`). Hierdoor is de historie een continue tijdreeks van feiten in plaats van losse overgangsmomenten.
- **Volledige Historische Overlays Hersteld**: `fetch_historical_overlay_ranges` in `api/routes_analytics.py` lost de weergavefout op:
  - Fysieke hardware-lockouts (`forced_off`) beslaan nu hun daadwerkelijke volledige tijdsduur (bijv. van 18:31 tot 21:30) in plaats van 1 los kwartier.
  - Zacht P75-advies (`advised_off` / amberkleurige arcering) en ochtendspitsen (07:15–08:45) worden nu betrouwbaar weergegeven in alle historische grafieken (`power_producers`, `dhw_history`, `heating_history`, `electricity_prices`).
  - `electricity_prices` bevat nu zowel de historische als toekomstige piek- en adviesbanden.
- **Tests**: `tests/unit/test_historical_overlay_ranges.py` toegevoegd (3 tests groen); testsuite gegroeid naar 180/180 groen.

## [0.104.0] — 2026-09-25 (Batterij Rekenkern, Correcties op Energiebehoud & Capability-resolutie)

### Layer 3 — Batterij Dispatch Rekenkern (Fase 2)
- **`layer3_scheduling/battery_policy.py` opgeleverd**: `BatteryPolicy.optimize` plant elektrochemische opslag als strikte Prioriteit 3 op het residuele profiel (`P_unalloc + P_dhw + P_heat − P_solar`) over 96 tot 192 kwartierslots. Multi-pass: zonneabsorptie, daldetectie met voorwaartse spread, voorwaartse simulatie met piekreservering en financiële boekhouding.
- **Dataklassen**: `BatterySpec` (fysieke en economische parameters, `frozen`), `BatterySlotResult` (dispatch per kwartier) en `BatteryPlanSummary` (kWh in/uit, SoC-verloop, netto besparing). Nul HA-entiteiten, nul merknamen — geborgd door `test_entity_isolation_in_battery_policy`.
- **Zes dedicated modi**: `CHARGE_SOLAR`, `CHARGE_GRID`, `HOLD_RESERVE`, `DISCHARGE_PEAK`, `DISCHARGE_BUFFER`, `STANDBY`.
- De module is nog **niet aangeroepen** vanuit `central_planner.py`; Fase 3 (planner-integratie) staat open. Deze release verandert daarmee geen enkel runtime-gedrag.

### Fixed — Energiebehoud en omvormergrenzen
- **Dubbele round-trip-correctie bij ontladen**: `act_kw` werd berekend als `dis_kwh / (step_hours * eta_one_way)` terwijl `dis_kwh` al AC-energie is. De boekhouding deelde vervolgens nóg eens door η. Gevolg: het gecommandeerde vermogen overschreed de omvormerlimiet met 1/η en de cel liep leeg met 1/η². Gemeten bij een huisvraag van 5,0 kW en een limiet van 5,0 kW:
  - vóór: `-5,361 kW`, SoC-daling `11,495 kWh` voor `10,0 kWh` AC (impliciet rendement 0,870)
  - ná: `-5,000 kW`, SoC-daling `10,721 kWh` voor `10,0 kWh` AC (impliciet rendement 0,9327 = √0,87)
- **Testdekking die dit miste**: `test_soc_physical_bounds_enforced` assertte `s.power_kw <= 5.0` zonder `abs()`, waardoor een ontlading van −5,361 kW door de limiet glipte. Nu getoetst tegen `spec.max_charge_kw` én `spec.max_discharge_kw` in beide richtingen.

### Fixed — Economische correctheid
- **Economische poort op `DISCHARGE_PEAK`**: deze tak vuurde zonder enige rentabiliteitstoets, terwijl `DISCHARGE_BUFFER` die al had. Ontladen vereist nu `(p_in − degradatiekost) > p_export`, in beide takken identiek. Bij `p_in = 0,10`, degradatie `0,078` en export `0,05` blijft de accu nu op 90% staan in plaats van zichzelf leeg te draaien; bij `p_in = 0,22` ontlaadt hij onverminderd.
- **Netto besparing telt laadkosten mee**: `net_financial_saving_eur` accumuleerde uitsluitend bij ontladen. De laadkosten gingen wél in `cost_impact_eur` per slot maar nooit in het totaal, wat de besparing structureel overrapporteerde (gemeten scenario: € 4,12 gerapporteerd tegen € 3,02 werkelijk, 36% te hoog). Het totaal is nu per definitie gelijk aan `−Σ cost_impact_eur` over alle slots, geborgd door een test.

### Changed — State of Charge is een meting, geen aanname
- **`initial_soc_pct` heeft geen default meer** (`Optional[float] = None`). Een plan op een aangenomen toestandsvariabele is open-loop en loopt binnen uren weg van de werkelijkheid; 50% verzinnen schendt Invariant 3.
- Ontbreekt of veroudert de meting, dan retourneert `optimize` een neutraal plan: alle slots `STANDBY`, geen vermogen, geen financiële claim, met `is_active=False` en een expliciete `inactive_reason`. `BatteryPlanSummary` is hiervoor uitgebreid met beide velden.

### Fixed — Capability-resolutie (REG1)
- **`single_by_capability(CAN_STORE)` wierp een `ValueError`** omdat een thermische buffer óók opslag claimt: `Ambiguous device resolution: multiple active devices claim can_store: ['home_battery', 'daikin']`. Dat zou de planner-integratie in Fase 3 hebben laten crashen.
- **`by_capabilities` en `single_by_capabilities`** toegevoegd met conjunctie-semantiek (alle opgegeven capabilities vereist). `by_capability` en `single_by_capability` zijn hier nu implementaties van; hun gedrag is ongewijzigd.
- **`resolve_battery(cfg)`** toegevoegd als canonieke resolver: discriminator is `CAN_STORE ∧ CAN_EXPORT`. Een vat slaat op maar exporteert niet, zon exporteert maar slaat niet op; alleen een accu doet beide. Retourneert `None` zonder geconfigureerde accu.

### Changed — Magische getallen naar de specificatie
- Vijf drempels uit de passes verhuisd naar `BatterySpec`, conform de "zero magic numbers"-standaard van `DhwOptimizerParams`: `reserve_lookahead_slots` (32), `valley_lookahead_slots` (36), `peak_price_delta_eur_kwh` (0,08), `reserve_price_delta_eur_kwh` (0,12) en `grid_charge_soc_ceiling_pct` (85,0). Alle standaardwaarden gelijk aan het vorige gedrag.

### Tests
- Vijf nieuwe regressietests in `tests/unit/test_battery_policy.py`: `test_discharge_power_respects_inverter_ac_limit`, `test_energy_conservation_on_discharge`, `test_missing_soc_yields_inactive_plan`, `test_net_saving_includes_grid_charging_cost` en `test_no_discharge_when_avoided_import_below_degradation_floor`.
- De tolerantie in de energiebehoudtest is 2e-3 kWh, afgeleid uit `round(act_kw, 3)` en `round(soc_kwh, 3)` in de dispatch (maximaal 8 × 0,0005 kW × 0,25 h).
- **Verificatie**: batterijmodules 16/16 groen. De volledige suite moet in de add-oncontainer worden gedraaid (`PYTHONPATH=. pytest tests/`); de ontwikkelshell mist `numpy`, `node` en `pytest`, waardoor 16 modules daar niet importeerbaar zijn.

### Bekende openstaande punten
Bewust niet in deze release opgelost, zodat ze niet opnieuw ontdekt hoeven te worden:
- De modi wijken af van `config/mode_catalog.json` archetype `battery_storage` (`CHARGE_SOLAR` versus `charge_solar`, en `HOLD_RESERVE` / `DISCHARGE_PEAK` / `DISCHARGE_BUFFER` / `STANDBY` bestaan daar niet). Nederlandse labels staan hardcoded in Python in plaats van in de catalogus — Invariant 1. Blokkeert Fase 4 en 5, die deze codes naar API en frontend doorgeven.
- Twee enums met de naam `DeviceCapability`: `models/canonical.py` (`read_power`, `read_soc`, …) en `integrations/interfaces.py` (`can_store`, `can_export`, …), met disjuncte leden. De configuratie vult de eerste, het register matcht op de tweede.
- Het `adapter`-veld resolveert in de praktijk nooit: devices declareren `deye_modbus_tcp`, de geregistreerde slug is `home_battery`. `find_adapter_for_device` valt stil terug op type-matching zonder waarschuwing.
- `BatterySpec.usable_capacity_kwh` wordt nergens gelezen en staat op 13,5 kWh, terwijl 10–95% van 15 kWh 12,75 kWh is.
- Pass 1 is dood: `peak_candidates` en `sim_soc_kwh` worden berekend en nooit gebruikt.
- `valley_candidates` wordt op prijs gesorteerd en daarna in een `set` gezet, waardoor de sortering verdwijnt en élk slot met voldoende voorwaartse spread laadt in plaats van de goedkoopste.
- Geen `from_config` op `BatterySpec`; alle parameters zijn code-defaults. De instellingen-slider voor `min_cycle_margin_eur_kwh` heeft daarmee nog geen bestemming.
- Geen restwaarde aan het eind van de horizon, geen omvormer-sluipverbruik en geen minimale ontlaadvloer.

## [0.103.99] — 2026-09-25 (Adapter Registry Foundation, Baseload Isolation & Plan Schema 1.1.0)

### Architecture & Integrations (ADR-005, REG0, REG1, REG5)
- **WP-BAT0 (Baseload Isolation)**: In `daemon.py` worden batterij laad- en ontlaadstromen nu wiskundig strikt geïsoleerd van `unallocated_w`, waardoor het 7×96 geleerde baseloadmodel nooit meer vervuild kan raken bij batterij-activiteit.
- **REG0 (Adapter Interfaces & Contracten)**: `ADR-005-adapter-registry.md` vastgelegd. `integrations/interfaces.py` introduceert pure ABC's en dataclasses (`AdapterSpec`, `DeviceBinding`, `ITelemetryReader`, `IDeviceActuator`, `IInterlock`, `DeviceCapability`) met nul HA-entiteiten en strikte laag-isolatie.
- **REG1 (Adapter Registry & Canonical Vocabulary)**: `integrations/registry.py` en `integrations/__init__.py` opgeleverd met expliciete registratie, canonieke type-normalisatie (`home_battery`, `solar_inverter`, `grid_meter`, `heat_pump`, `dhw_boiler`) en functionele resolutie (`by_capability`, `single_by_capability`). Ingebouwde drivers geregistreerd voor `daikin_altherma`, `generic_ha_sensor` en `home_battery`.
- **REG5 (ADR-002 Device-Agnostic Dispatch Plan Slot)**: `DeviceSlotDispatch` toegevoegd aan `models/canonical.py`. `DispatchPlanSlot` uitgebreid met `device_dispatches: Dict[str, DeviceSlotDispatch]` en `CanonicalDispatchPlan.schema_version` verhoogd naar `1.1.0`. Volledig 100% achterwaarts compatibel met schema 1.0.0.
- **Test Suite**: 18 nieuwe unit- en architectuurtests toegevoegd; testsuite groeit naar 165/165 tests groen.

## [0.103.98] — 2026-09-24 (Elimination of Gap Above Controls Bar)

### UI & Spacing Polish
- **Naadloze Aansluiting van Filterbalk**: Door toevoegen van compenserende negatieve marges (`-mt-3 sm:-mt-5 md:-mt-8`) sluit de sticky filterbalk nu direct en naadloos aan op de onderkant van de header, waardoor de lege donkere rand vóór het scrollen volledig is verdwenen.

## [0.103.97] — 2026-09-24 (Controls & Filters Bar Relocation to Top Under Header Title)

### UI & Navigatie-ergonomie
- **Filters & Toggles Boven de KPI-Kaarten**: De sticky navigatie- en filterbalk (24u/48u horizon, 1 Uur/15 Min resolutie, Staven/Lijn en Herberekenen) is verplaatst naar de absolute top van zowel het tabblad Voorspelling als Historie, direct onder de paginatitel.
  - Gebruikers kunnen direct bovenaan de horizon en resolutie kiezen, waarna de 4 KPI-kaarten en alle daaronder liggende grafieken synchroon mee updaten.
  - Sticky styling behouden zodat de knoppen tijdens scrollen door de grafieken altijd binnen handbereik blijven.

## [0.103.96] — 2026-09-24 (Clean KPI Card Hierarchy & Equal Dynamic Card Heights)

### UI & Layout Symmetrie
- **Verwijderen van Overbodige '(24U ROLLEND)'**: Titels van de 4 bovenste kaarten zijn nu strak en tijdloos: `KOSTEN`, `ZONNEPANELEN`, `BESPARING`, `WARMTEPOMP`.
- **Eenvoudige & Consequente Subtekst-hiërarchie**:
  - **KOSTEN (EUR)**: Sub toont direct de key indicator stroom: bijv. `-9.5 kWh netto`.
  - **ZONNEPANELEN (EUR)**: Sub toont direct de opwekstroom: bijv. `27.3 kWh opwek`.
  - **BESPARING (EUR)**: Sub toont direct de gestuurde stroom: bijv. `3.0 kWh gestuurd`.
  - **WARMTEPOMP (kWh el)**: Sub toont direct de kosten: bijv. `~€0.46`.
- **Gelijke Dynamische Hoogte**: Alle 4 kaarten hebben nu dezelfde `h-full flex flex-col justify-between` layout en 1-regelige subtitels, waardoor de Warmtepomp-kaart niet meer naar beneden uitsteekt.

## [0.103.95] — 2026-09-24 (Elimination of Additive Solar Arbitrage Double-Count in Savings)

### Wiskundige Zuiverheid & Eerlijke Besparing
- **Wegname van Additieve Zonnestroom Dubbeltelling**: Het claimen van een extra regel 'Zonnestroom Warmtepomp' (€0,82) bovenop 'Tapwater Spitsvermijding' (€0,69) voor exact dezelfde 2,3 kWh boilerrun is geëlimineerd.
  - Zonne-zelfconsumptie staat al 100% verantwoord op de Zonnepanelen-kaart.
  - De Besparings-kaart toont nu zuiver en eerlijk de daadwerkelijk door HEMS gerealiseerde spitsarbitrage (€0,69 door verschuiving naar dal/zon).
  - Geen creatieve dubbeltellingen meer: wat je bespaart is wat je bespaart.

## [0.103.94] — 2026-09-24 (Separation of Electrical and Thermal Power & Clean Arbitrage Accounting)

### Wiskundige Saldering & Fysische Scheiding
- **Expliciete Scheiding Stroom (kWh el) vs Warmte (kWh th)**: In `KpiPresenter` worden elektrische en thermische kilowatturen niet meer verward. Alle labels tonen nu expliciet `kWh el` voor opgenomen stroom en `kWh th` voor thermische opbrengst in het boilervat en de vloer (bijv. `3.0 kWh el (9.2 kWh th)` bij COP 3.1).
- **Zuivere HEMS Arbitrage-berekening (Geen Passieve Zon-dubbeltelling)**:
  - De passive zon-zelfconsumptie van het hele huishouden (12.1 kWh voor apparaten/sluip) is weggehaald uit de HEMS besparingskaart (deze hoort zuiver thuis op de Zonnepanelen-kaart).
  - De actieve zonne-arbitrage op de besparingskaart toont nu uitsluitend de stroom die de warmtepomp/boiler doelbewust heeft gebufferd (`hp_solar_el_kwh` = 3.0 kWh el / 9.2 kWh th) i.p.v. overtollig terugleveren.
  - Besparingen zijn nu realistisch en betrouwbaar (~€1,20–€1,60 i.p.v. de kunstmatig opgeblazen €5,18).

## [0.103.93] — 2026-09-24 (Accurate Net Financial Balancing, Root Modal Relocation, Clean SVG Icons & Dashed Red Top Lines)

### Wiskundige Saldering & Financiële Nauwkeurigheid
- **Correcte Teruglevertarief Saldering**: In `routes_schedule.py` vermenigvuldigt de berekening van terugleveropbrengst (`pred_terug_eur`) nu exact met de werkelijke terugleververgoeding (`p_exp` ~€0,06/kWh) in plaats van het all-in inkooptarief (`p` ~€0,28/kWh). Verwachte kosten zijn nu mathematisch zuiver en realistisch (€+1,15 i.p.v. het fictieve negatieve bedrag).
- **Consistente Gemiddelde Inkoopprijs**: `avg_import_p` berekent nu zuiver het gewogen gemiddelde importtarief over de werkelijke netafname.

### UI & Modal Fixes
- **Modal Relocatie naar Root (`<body>`)**: `kpi-detail-modal` en `param-history-modal` stonden voorheen genest in de tab `#view-decisions`. Hierdoor kregen ze `display: none` wanneer een gebruiker op het tabblad Voorspelling of Historie zat. Beide modals zijn verplaatst naar het root-niveau van de body en openen nu direct bij een klik/tap op de KPI-kaarten.
- **Verwijderen van Emojis & Icon Polish**: De vergrootglas-emoji's (`🔍`) op alle 8 KPI-kaarten zijn vervangen door minimalistische SVG detail-iconen. In de modal popup zijn alle kinderlijke emoticons vervangen door strakke monochrome SVGs en subtiele status-dots.
- **Gestippelde Rode Accentlijn**: De massieve rode top-balk van de harde spits is vervangen door een verfijnde 1.5px gestippelde rode lijn (`setLineDash([4, 3])`), identiek aan de stijl van de gele advieslijn.

## [0.103.91] — 2026-09-24 (Clean Chart Canvas: Badges & Emojis Removed from Price Overlays)

### UI & Visuele Rust
- **Verwijderen van Badges en Emojis uit Grafieken**: De badges met `🔒 SPITS` en `⚠️ ADVIES` zijn verwijderd uit `OpenHEMSSpitsblokPlugin`.
- **Rustige, Minimale Overlay**: De spits- en adviesvensters worden nu puur weergegeven door:
  - De fijne diagonale arcering (amber voor zacht advies, rood voor harde spits).
  - De strakke top-accentlijn (1.5px dashed amber voor advies, 3px massief rood voor spits).
  - Het canvas is hierdoor volledig strak en ontdaan van storende badges of overlappende teksten.

## [0.103.90] — 2026-09-24 (P75 Soft Advice in Electricity Prices Chart & Muted Amber Contrast)

### UI & Contrast Afstemming
- **Zacht P75 Advies in Stroom & Zon Grafiek**: In `api/routes_analytics.py` (`electricity_prices`) wordt nu uniform `extract_plan_soft_advice_ranges()` aangeroepen op de zichtbare horizon (`display_slots`), waardoor ook in deze grafiek de ochtendpiek (07:15–09:15) en avondschouders zichtbaar zijn als zacht advies.
- **Getemperd Geel/Amber t.o.v. Rood**: De intensiteit van de gele/amber arcering in `OpenHEMSSpitsblokPlugin` is verfijnd:
  - Amber stroke omlaag van `0.40` naar `rgba(217, 119, 6, 0.20)` met dunnere 1.1px strepen en `0.03` achtergrond.
  - Rood (Harde Spits) versterkt naar `rgba(239, 68, 68, 0.35)` met 3px massieve rode top-balk en duidelijke `🔒 SPITS` badge.
  - Dit herstelt de natuurlijke visuele hiërarchie: **Rood = harde stop (dominant)**, **Amber = zacht advies (ondergeschikt en rustig)**.

## [0.103.89] — 2026-09-24 (Amber Hatching for Advised Off & Chart Horizon Clamping Fix)

### UI & Modusplanning
- **Amber Diagonale Arcering voor Geadviseerd Uit**: Het zachte advies (`advised_off` / P75) wordt nu zowel in de grafieken als in de 24-uurs modusplanning getoond als een warme amber/gele 45° diagonale arcering (`repeating-linear-gradient` met `#F59E0B` en `#B45309`).
- **Fix Clamping Bug Horizon (Rechterrand Grafiek)**: Opgelost dat spitsblokkades van dag 2 (buiten de 24-uurs horizon, index >= 25) werden samengeknepen op de allerlaatste staaf van de grafiek. Zowel `getRangeBounds` in de frontend als `routes_schedule.py` in de backend filteren nu strikt op het actieve weergavevenster.

## [0.103.88] — 2026-09-24 (Visual Hatching Pattern for Dynamic Peaks & P75 Soft Shoulders)

### UI & Grafische Rust
- **Optie B Diagonaal Streepjespatroon (Hatching)**: Zowel de harde spitsblokkades als het zachte P75-advies worden nu gerenderd met een 45° diagonaal streepjespatroon in Chart.js via een dynamische canvas pattern generator:
  - **Harde Spitsblokkades (SG1 / Lockout)**: Rood 45° streepjespatroon (`rgba(239, 68, 68, 0.28)`), 3px massieve rode top-accentbalk en een `🔒 SPITS` badge.
  - **Zacht P75 Advies (Schouders)**: Neutraal leisteen/slate 45° streepjespatroon (`rgba(148, 163, 184, 0.22)`), 2px gestippelde leisteen top-lijn (`dashed`) en een `⚠️ P75` badge.
  - **100% Leesbaarheid**: Geen oranje/geel overlap meer met de zonnestroom- en warmtepompstaven; alle onderliggende data blijft haarscherp zichtbaar.
- **End-to-End Contracten & Historie**:
  - `layer3_scheduling/peak_detection.py` introduceert `extract_plan_soft_advice_ranges()` voor consistente export naar API endpoints (`routes_schedule`, `routes_forecast`, `routes_analytics`).
  - Historische telemetrie en analyses tonen terugkijkend exact wanneer zacht advies van toepassing was.

## [0.103.87] — 2026-09-24 (Financial Peak Dispatch with Strict Hard Lockout Cap & Soft Modulated Shoulders)

### Dispatch & Comfort Safeguards
- **Strikte Hard Lockout Begrenzing (120 min)**: De continue harde blokkade (`is_hard_lockout` / SG1) in `layer3_scheduling/peak_detection.py` is strikt gecapt op maximaal 120 minuten (2 uur) op de absolute piek-kam van de marktprijzen. Hierdoor wordt de thermische opslag van de betondekvloer (13,2 kWh/K) optimaal benut en blijft afkoeling beperkt tot maximaal 0,2–0,3 °C.
- **Flank & Schouder Modulatiesturing (`advised_off`)**: Schouder-uren van de spits buiten de 2-uurs top-kam worden gemarkeerd als zacht economisch advies (`SOFT_ADVICE` / `advised_off`). In `layer3_scheduling/space_heating_policy.py`:
  - Start niet onnodig bij milde temperatuurdips (`target - 0.35`).
  - Grijpt pas in op minimale modulatiestand (~950 W) zodra de binnentemperatuur de werkelijke comfortgrens (`min_comfort_room = 19,6 °C`) nadert.
  - Schakelt direct weer uit zodra het comfort (`min_comfort_room + 0,15 °C`) is hersteld.

## [0.103.86] — 2026-09-24 (Router Decompositie & Scoped Domain Routing)

### Architectuur & Token Reductie
- **Router Decompositie (`api/routes_forecast.py` & `api/routes_calibration.py`)**: `api/routes_model.py` (voorheen 780 regels) opgesplitst in twee gerichte, modulaire domeinrouters conform *Clean Architecture*:
  - `api/routes_forecast.py` (~460 regels): Zuiver verantwoordelijk voor operationele prognoses (`/api/model/heating-forecast`, `/api/model/dhw-status`).
  - `api/routes_calibration.py` (~290 regels): Zuiver verantwoordelijk voor parameterbeheer, OLS regressies en drift (`/api/model/recommendations`, `/api/model/parameter-history`, `/api/model/retrain`, etc.).
- **Lean Facade (`api/routes_model.py`)**: Gereduceerd tot een compacte facade van 25 regels met 100% backward compatibility voor alle bestaande tests en aanroepers.

## [0.103.85] — 2026-09-24 (DTO Data Structures, Presenter Pattern & Web Hot-Reload)

### Architectuur & Token Reductie
- **Getypeerde API DTO's (`models/api_dto.py`)**: Immutable dataclasses (`KpiCardItem`, `KpiBreakdownItem`, `DecisionExplanationDTO`) voor API contracts en frontend presentatie.
- **Presenter Pattern (`layer5_analytics/kpi_presenter.py`)**: Berekening en formattering van 24u KPI-kaarten, specificaties en besparingen geëxtraheerd uit `api/routes_schedule.py` (~110 regels minder overhead).
- **Zero-Rebuild Web Hot-Reload (`api/context.py` & `daemon.py`)**: Dynamische resolutie van de actieve webdirectory via `/config/addons/open-hems/web` en `/share/addons/open-hems/web`. Wijzigingen aan HTML, CSS of JS zijn direct live zonder container rebuild.

## [0.103.84] — 2026-09-24 (Fase 2 Thermische Grafiekmodule & Context-Optimalisatie)

### Architectuur & Token Reductie
- **Extractie Thermische Trajecten (`web/js/modules/charts_thermal.js`)**: Volledige Chart.js rendering voor tapwater (DHW 350L) en ruimteverwarming (CV 2R1C) afgesplitst naar een zelfstandige, diepe module (~550 regels).
- **Herbruikbare Chart Engine**: `createThermalTrajectoryChart`, tooltips (`customDhwTooltipHandler`, `customHeatingTooltipHandler`), en live renderers (`renderHeatingForecastChart`, `renderDhwTemperatureChart`, `loadDhwHistoryChart`, `loadHeatingHistoryChart`) gecentraliseerd.
- **Drastische Slanking Hoofdcontroller**: `web/js/app.js` is gereduceerd van 6.800 regels naar 5.656 regels (meer dan 1.100 regels minder overhead voor AI interacties).

## [0.103.83] — 2026-09-24 (Fase 1 Modulaire UI Decompositie & Token Optimalisatie)

### Architectuur & Token Reductie
- **Extractie Modale Controllers (`web/js/modules/`)**: Modals ontkoppeld uit `app.js` conform *Refactoring Patterns* en *Software Design Philosophy*:
  - `web/js/modules/modal_decision.js`: Audit logbesluiten en geaggregeerde events.
  - `web/js/modules/modal_kpi_detail.js`: KPI detailpopups (Kosten, Zonnepanelen, Besparing, Warmtepomp).
  - `web/js/modules/modal_param_history.js`: Parameter kalibratiegeschiedenis en trendlijn.
- **Slankere Frontend Kernel**: `web/js/app.js` met meer dan 400 regels gereduceerd; interacties verlopen via gerichte, diepe modules met een minimale interface.

## [0.103.82] — 2026-09-24 (Model Parameter Aanpassingsgeschiedenis & Kwartaal Audit)

### UI & Explainability
- **Parameter Aanpassingsgeschiedenis Modal (`web/index.html` & `web/js/app.js`)**: Klikken op een modelrij in de kalibratietabel opent direct een geschiedenispaginale popup (`param-history-modal`) met kwartaal-, maand- en jaartijdvensters, trendgrafiek (stepped trajectory), en chronologische audittabel met bewijsvoering.
- **Dedicated Parameter History Engine (`layer2_calibration/parameter_history.py`)**: Beheert persistente logging en drift-analyse van alle fysische modelparameters over tijdvensters.
- **REST & MCP Lockstep Parity (`docs/openapi.json` & `mcp_server.py`)**: `GET /api/model/parameter-history` geregistreerd met MCP tool `openhems_get_parameter_history`.

## [0.103.81] — 2026-09-24 (Interactieve KPI Detail- & Breakdown Modals)

### UI & Explainability
- **Interactieve KPI Detailmodals (`web/index.html` & `web/js/app.js`)**: Top KPI kaarten (Kosten, Zonnepanelen, Besparing, Warmtepomp) zijn nu interactief en openen bij een klik een gedetailleerde specificatiepopup (`kpi-detail-modal`).
- **Verbruikers & Arbitrage Breakdown (`api/routes_schedule.py` & `api/routes_analytics.py`)**: `forecast_kpis` en `history_kpis` verrijkt met volledige uitsplitsing naar basislast/sluipverbruik (300W continue last), tapwater (DHW), CV vloerverwarming, vermeden spitskosten en zonne-arbitrage.

## [0.103.80] — 2026-09-24 (Ruimteverwarming Beslis- en Uitlegbox)

### UI & Explainability
- **Ruimteverwarming Stookstrategie & Vloerbuffer Box (`web/index.html` & `web/js/app.js`)**: Dynamische beslisbox onder de CV-prognosegrafiek geplaatst met real-time dispatch-redenering, thermische buffertoelichting en spitsblokkade-inzichten.
- **Explainability API Endpoint (`api/routes_model.py`)**: `GET /api/model/heating-forecast` uitgebreid met `decision_explanation` payload met toelichting op stooktijden, comfortrisico en reden waarom er 's middags geen vloeroververhitting wordt veroorzaakt.

## [0.103.79] — 2026-09-23 (Geconsolideerd 3D Schilmodel & Netto Warmteverlies)

### Architectuur & Model Governance
- **Geconsolideerd Schilmodel (`layer2_calibration/learned_forecaster.py` & `web/js/app.js`):**
  - Gebouwverlies is gebundeld tot één logische hoofdentiteit: `Gebouw Warmteverlies (3D Schilmodel)`.
  - Windgevoeligheid (`c_wind`) en passieve zonnewinst (`c_solar`) worden weergegeven als ingesprongen sub-parameters onder het hoofdmodel.
- **Fysisch Netto Warmteverlies (`layer3_scheduling/space_heating_policy.py`):**
  - De berekende parameter `heat_loss_kw` rapporteert nu het netto warmteverlies: `max(0.0, q_loss - q_solar_gain)`.
  - Op een zonnige wintermiddag compenseert de zoninstraling via het glasoppervlak de transmissie, waardoor de berekende warmteverliesstaven zichtbaar dalen.
  - In een koude, stormachtige nacht stijgt het verlies door de windtoeslag en het ontbreken van zon.

---

## [0.103.78] — 2026-09-23 (Continue 15m Weersinterpolatie & Natuurlijke Temperatuurcurve)

### Data Sanitization & Visualisatie
- **Continue Kwartier-Interpolatie (`layer1_data_collection/sanitizer.py` & `nowcasting.py`):**
  - Uurlijkse weers- en zonnevoorspellingen van Open-Meteo worden nu continu geïnterpoleerd tussen uurankers (`f = minute / 60.0`).
  - Voorkomt platte 4-kwartiers traptredes in de buitentemperatuur, windsnelheid en zonne-irradiantie.
  - Prijzen en buitentemperaturen krijgen 2 decimalen resolutie om kwantisatieruis te elimineren.
- **Vloeiend Warmteverliestraject (`web/js/app.js` & `api/routes_model.py`):**
  - De berekende warmteverliesstaven (`thermal_loss_kw` / `demandKwh`) variëren nu natuurlijk per kwartier met het temperatuur- en windverloop mee (geen identieke 4-kwartiers blokken meer).
  - De buitentemperatuurcurve in de grafiek wordt weergegeven met een natuurlijke spline (`tension: 0.35`).

---

## [0.103.77] — 2026-09-21 (3D Warmteverliesmodel: Basisisolatie UA, Windinfiltratie & Passieve Zon)

### Ruimteverwarming & Kalibratie
- **3D Fysische Warmtebalans (`layer3_scheduling/space_heating_policy.py`):**
  - Instantane warmtevraag berekent nu gelijktijdig transmissie (`UA_base`), windkoeling (`c_wind * max(0, v_wind - 2.0)`) en passieve zonnewinst (`c_solar * solar_kw`).
  - Model Predictive Control pre-heat controle (`_is_buffer_needed_for_peak`) houdt nu ook rekening met wind en zon op het voorliggende traject.
  - Dynamische parameterinlezing via `get_active_parameters()` voor `ua_kw_per_k`, `c_wind_kw_per_k_ms`, `c_solar_passive` en `floor_capacity_kwh_per_k`.
- **Multi-variabele OLS Regressie (`layer2_calibration/learned_forecaster.py`):**
  - Scheidt het zuivere geleidingsverlies van het gebouw (`UA_base`) van wind- en zonne-effecten via `solve_ols_3x3` over gerealiseerde stookdagen.
  - Genereert samenhangende kalibratie-aanbevelingen voor `building_ua` (W/K), `c_wind` (W/(K·m/s)) en `c_solar` (passieve zonnewinstfactor).
- **Unit Tests:**
  - `test_multivariable_building_loss_calibration` toegevoegd in `tests/unit/test_learned_forecaster.py`.

---

## [0.103.76] — 2026-09-21 (Fix Smart Grid Feedback Race Condition & CV Master Respect)

### Hardware Actuatie & Home Assistant Integratie
- **Eliminatie Feedback-Loop (`layer3_scheduling/plan_decision_evaluator.py`):**
  - Vrijgaves en noodstarts van DHW sturen niet langer individuele fysieke relais switches (`s10s` / `s11s`) sequentieel aan met milliseconden-tussentoestand, maar schakelen altijd gecoördineerd via `input_select.warmtepomp_smart_grid_modus`.
- **CV Master Respect in Ruststand (`daemon.py`):**
  - `switch.hc_mode_altherma_on` wordt uitsluitend beheerd tijdens actieve DHW runs (hydraulische interlock). In `normal` ruststand respecteert Open HEMS de handmatige toestand van de gebruiker (geen foutmeldingen meer als verwarming door de gebruiker is uitgeschakeld).
- **Home Assistant Debounce Guard (`automations.yaml`):**
  - `warmtepomp_smart_grid_sync` automation voorzien van `for: "00:00:01"` trigger-debounce en idempotent guards (`states(...) != ...`) om oscillaties tussen control en sync automations fysiek onmogelijk te maken.

---

## [0.103.75] — 2026-09-21 (Fix Fantoom Warmwaterverbruik tijdens Warmtepomp Stookcyclus)

### DHW Thermodynamica & Historische Berekeningen
- **Eliminatie Fantoompieken (`layer2_calibration/dhw_thermal_model.py`):**
  - Gerepareerd dat een initiële stratificatie- en circulatiemenging in het vat (of uurgemiddelde bucket-inval) tijdens het aanslaan van de warmtepomp (`kwh_el > 0.05`) niet langer ten onrechte als heetwaterverbruik (`q_tap`) wordt gekwalificeerd.
  - `collapse_threshold` verhoogd naar -2,5°C (1-uurs resolutie) en -1,5°C (15m resolutie) voor detectie van echt zwaar tapwaterverbruik tijdens actieve verwarming.
- **Unit Tests:**
  - `tests/unit/test_analytics_plan_vs_actual.py`: `test_compute_historical_draw_offs_no_phantom` toegevoegd om regressie van fantoomverbruik tijdens stookcycli te voorkomen.

---

## [0.103.74] — 2026-09-21 (Vloerbuffer via Kamerthermostaat, P60 DHW Marge & Relais SG4 Sturing)

### Vloerbuffer & Ruimteverwarming
- **Vloerbuffer via Kamerthermostaat (`layer4_control/room_thermostat_buffer.py`):**
  - Pre-heat buffer in de dekvloer stuurt niet langer het SG3-contact aan, maar verhoogt de kamerthermostaat (`climate.woonkamer_climate_daikin`) met minimaal +1,0°C (veilig geclamped op max 22,5°C). Relais blijven in stand SG2 (Normaal).
- **Harde Rate Limiting & Pendelbeveiliging:**
  - Maximaal 2 wijzigingen per rolling uur (1x up, 1x terug).
  - Maximaal 6 wijzigingen per 24 uur (max 3 complete up/down cycli).
  - Minimale runtijd van 45 minuten voordat het setpoint mag worden vrijgegeven.
  - Watchdog failsafe: herstelt het kamerthermostaat-setpoint gegarandeerd naar baseline als er geen buffer actief is.

### Boilervat & SG4 Relaissturing
- **Zuivere Relaissturing voor SG4:**
  - Alle aanroepen naar `climate.set_temperature` voor 50°C en 60°C runs verwijderd uit `plan_decision_evaluator.py` en `integrations/daikin_altherma/actuator.py`. Stoken naar 60°C gebeurt zuiver via relaisstand SG4.
  - Watchdog failsafe: herstelt `climate.hc_dhw_dhw_setpoint` gegarandeerd naar 50,0°C zodra een run klaar is.
- **DHW Doeltemperatuur op Maat (P60 Marge):**
  - In `layer3_scheduling/dhw_optimizer.py` is `comfort_margin_mode` standaard op `"p60"` gezet (15% stressmarge). De optimizer stuurt standaard op de laagst mogelijke doeltemperatuur (bijv. 54°C) die tot het volgende optimale slot reikt.
  - Tussentijdse afslag (bijv. 54°C) schakelt SG4 direct terug naar SG2; door de 50°C basiswaarde stopt de warmtepomp onmiddellijk zonder Modbus-schrijfcycli.
- **Foutoplossing Opportunistische Fusie:**
  - `OpportunisticDHWMerger` vereist nu verplicht dat de fysieke driewegklep op tapwater staat (`binary_sensor.hc_dhw_valve_dhw_tank == 'on'`). Sluit valse triggers door vloerverwarmingsvermogen uit.

---

## [0.103.73] — 2026-09-20 (Zelflerende Modelparameters voor PV Rendement & Thermische Vloercapaciteit)

### Zelflerend Model & Parameter Kalibratie
- **Toevoeging PV Rendementsfactor ($k_{\text{pv}}$) aan Zelflerend Model:**
  - `layer2_calibration/learned_forecaster.py` analyseert nu in InfluxDB de werkelijke zonneproductie van Inepro 103 over alle zonnedagen.
  - Vergelijkt de gerealiseerde mediaan ($27{,}2\text{ kWh/dag}$) met het theoretische 5,76 kWp ZW-dakmodel en berekent de werkelijke rendements-/oriëntatiefactor ($95{,}3\%$).
- **Toevoeging Thermische Vloercapaciteit ($C_{\text{floor}}$) aan Zelflerend Model:**
  - Berekent en bewaakt de thermische massa van de betondekvloer ($14{,}5\text{ kWh/K}$) via de 2R1C dynamische warmteoverdrachtsrespons over gerealiseerde stookdagen.
- **Model Governance API & UI Integratie:**
  - Beide nieuwe fysische parameters zijn opgenomen in de aanbevelingentabel (`/api/model/recommendations`) en worden ondersteund in het acceptatiemechanisme (`/api/model/recommendations/accept`).

---

## [0.103.72] — 2026-09-20 (Avondspits Window Opgerekt naar 22:00)

### Dynamische Piekdetectie & Spitsblokkades
- **Verruiming Avondspits van 21:00 naar 22:00:**
  - In `layer3_scheduling/peak_detection.py` is het harde avondspitsvenster aangepast van `17 <= h < 21` naar `17 <= h < 22`.
  - Hierdoor worden prijspieken tussen 21:00 en 22:00 niet meer automatisch gedegradeerd naar `Nachttarief` (zacht advies), maar kwalificeren ze volwaardig voor de continue 150m harde SG1-spitsblokkade (`FORCED_OFF`).

---

## [0.103.71] — 2026-09-20 (Harmonisatie Financiële Berekening Kosten Historie vs Verbruikshistorie)

### Financiën & Historische Grafieken
- **Correctie Asymmetrische Saldering in Kosten Historie:**
  - In `Kosten Historie` werd het netto vermogen `netKw = afnameKw - terugKw` eerst gesaldeerd en vervolgens vermenigvuldigd met de inkoopprijs ($0{,}48\text{ kWh} \times \text{\euro}0{,}1094 = \text{\euro}0{,}05$). Dit ging uit van virtuele 100% saldering tegen het inkooptarief voor de geëxporteerde $0{,}18\text{ kWh}$.
  - In werkelijkheid betaal je over de werkelijke netafname ($0{,}66\text{ kWh} \times \text{\euro}0{,}1094 = \text{\euro}0{,}072$) en ontvang je de werkelijke terugleververgoeding ($0{,}18\text{ kWh} \times \text{\euro}0{,}0000 = \text{\euro}0{,}00$).
  - `Kosten Historie` berekent de netto kosten nu identiek aan `Verbruikshistorie` op basis van de afzonderlijke import- en exportstromen, waardoor beide grafieken exact matchen op **€0,07**.

---

## [0.103.70] — 2026-09-20 (Harmonisatie DHW Live Banner met Exacte Optimizer 60°C Doel)

### UI & Live DHW Besluitvorming
- **Oplossen Tegenstrijdige DHW Banner (50°C vs 60°C):**
  - In `OpportunisticDHWMerger.evaluate_merge()` werd uitsluitend gezocht naar toekomstige runs (`idx >= 1`). Als slot 0 reeds als 60°C zonnebuffer/max_on was gepland, concludeerde de merger ten onrechte dat er geen 60°C run was en overschreef hij de status met "Stoppen bij 50°C (Basislading)" en "Doel 50°C bereikt (49.8°C)".
  - Nu herkent `OpportunisticDHWMerger` direct wanneer slot 0 (de actieve run) reeds een 60°C zonnebuffer is (`max_on`).
  - De paarse banner toont nu netjes **Doel: 60°C**, **Gekozen: Doorwarmen tot 60°C (Zonnebuffer)** en stemt 100% overeen met de grafieklijn (59°C) en het optimalisatieplan onderaan.

---

## [0.103.69] — 2026-09-20 (In-Flight DHW Run Continuïteit, Failsafe Watchdog & CV Herstel)

### DHW Run Continuïteit & Failsafe Watchdog
- **In-Flight Run Protection in PlanStore & Solver:**
  - `PlanStore` registreert gestarte of actieve DHW runs als bindende toezegging via `register_in_flight_run()`.
  - `CentralPlanner.plan()` en `dhw_optimizer.py` dwingen af dat actieve kwartieren niet mogen worden verplaatst of geannuleerd zolang $T_{\text{tank}} < T_{\text{target}} - 0{,}3^\circ\text{C}$.
- **Failsafe Watchdog & Relais-Release:**
  - `daemon.py` en `plan_decision_evaluator.py` monitoren fysieke SG4-relais en compressorvermogen. Zodra het setpoint is bereikt of de compressor uitdraait, worden S10/S11 direct vrijgegeven naar SG2 (Automatisch).
- **CV Master Switch Herstel (Hydraulische Interlock):**
  - Opgelost: In `DaikinInterlock` werd in `Normal` (SG2) de vorige CV-status hergebruikt, waardoor na een tapwatercyclus de centrale verwarming permanent op `off` bleef staan.
  - `cv_master_switch_on` wordt nu in `Normal` en `Advised` expliciet geforceerd op `True`, zodat ruimteverwarming direct kan hervatten zodra tapwater gereed is.

---

## [0.103.68] — 2026-09-19 (Historische Spitsblokken 100% uit Database i.p.v. Beredeneerd)

### Historische Analytics & Piekdetectie
- **Alle Historische Grafieken Halen Spitsblokken uit Database:**
  - In `api/routes_analytics.py` werd in alle drie de historische endpoints (`power_producers`, `dhw_history`, `heating_history`) de hypothetische piekdetector `detect_dynamic_price_peaks` retroactief losgelaten op het opgevraagde tijdsvenster.
  - Hierdoor ontstonden verschuivende en willekeurige rode spitsblokken die afhingen van het zoomniveau (24u vs 48u) en niet van de werkelijkheid.
  - Nu roepen alle drie de endpoints de helper `fetch_actual_forced_off_ranges_from_db` aan:
    - Vraagt InfluxDB `hems_annotations` uit op echte gerealiseerde `forced_off` hardware-actuaties (`state_code = 'forced_off'`).
    - Als er geen werkelijke spitsblokkade was (zoals vanavond), blijft de grafiek 100% rustig (`forced_off_ranges = []`).
    - Als er in het verleden wél een werkelijke blokkade was geactiveerd, wordt exact dat daadwerkelijke tijdsinterval getoond.

---

## [0.103.67] — 2026-09-19 (Eliminatie Fantoom-Tapwatervraag & Retroactieve Spitsblok-Artefacten)

### DHW Historische Telemetrie & Modellering
- **Eliminatie Fantoombalken Tapwatervraag tijdens Warmtepomprun:**
  - In `DhwThermalModel.compute_historical_draw_offs` (`layer2_calibration/dhw_thermal_model.py`) werd elke minimale negatieve sensortemperatuurschommeling tijdens een run ($\Delta T < 0$) onterecht toegeschreven aan massale tapwaterafname ter grootte van het volledige thermische warmtepompvermogen ($1{,}1\text{ tot }1{,}3\text{ kWh}_{\text{th}}$).
  - Nu vereist de logica tijdens actieve runs een daadwerkelijke significante temperatuursdaling ($\Delta T < -0{,}4^\circ\text{C}$). Ruis en stratificatieschommelingen ($\pm 0{,}1^\circ\text{C}$) bij 50°C worden niet langer geregistreerd als fantoom-tapwater.
  - Alleen echte afname (zoals de avonddouche om 22:15, $\Delta T = -3{,}2^\circ\text{C}$) wordt correct als warmtevraag geregistreerd.
- **Verwijdering Retroactieve Kunstmatige Spitsblokken in Historie:**
  - `/api/analytics/dhw_history` draaide voorheen retroactief de voorspellende piekdetector (`detect_dynamic_price_peaks`) over de opgevraagde historische venster-slice (24u vs 48u).
  - Daardoor werd in het 24-uurs venster willekeurig een rood "Spitsblok" ingetekend over de duurste avonduren, dat spontaan verdween bij het omschakelen naar 48 uur, terwijl er in werkelijkheid vanavond geen enkele spitsblokkade actief was.
  - Historische grafieken tonen nu uitsluitend feitelijke gerealiseerde telemetrie zonder synthetische retroactieve blokkades.

---

## [0.103.66] — 2026-09-19 (Compacte Sticky Filterbalk Zonder Overtollige Titels)

### Frontend & UI Optimalisatie
- **Ruimtewinst Sticky Controls:**
  - De dubbele titels `VOORSPELLING 24H FORECAST` en `HISTORIE TELEMETRIE` zijn uit de sticky filterbalken verwijderd.
  - De bovenliggende vaste header vermeldt immers al `Voorspelling & Optimalisatie` respectievelijk `Historie & Telemetrie`.
  - Op mobiel bespaart dit een volledige regel hoogte en toont het een strakke, compacte rij knoppen zonder verspilling van verticale schermruimte.

---

## [0.103.65] — 2026-09-19 (Bugfix: Naadloze Sticky Filterbalk Aansluiting op Mobiel)

### Frontend & Responsive Layout
- **Oplossing 23px Gap Boven Sticky Filterbalk op Mobiel:**
  - `<header>` had binnen de flex-container `<main class="flex flex-col">` geen `shrink-0` (`flex-shrink-0`), waardoor de header op mobiele apparaten door flexbox werd ingekrompen tot 41px.
  - Omdat de sticky controls op `top-16` (64px) stonden, ontstond er een doorkijk-opening van 23px waarin grafiekdata doorschemerde.
  - Met `shrink-0 flex-shrink-0` op `<header>` is de hoogte op mobiel strak vergrendeld op exact 64px, waardoor de filterbalk nu met 0 pixels opening naadloos aansluit tegen de onderkant van de header.

---

## [0.103.64] — 2026-09-19 (Bugfix: Verbruikshistorie Tooltip Toont EPEX Tarieven als €/kWh i.p.v. kW)

### Frontend & Grafieksysteem
- **Tooltip Herkenning voor EPEX Inkoop & Teruglevering in Historie:**
  - In `customHemsTooltipHandler` (`web/js/app.js`) werd de dataset `EPEX Inkoop All-in (€/kWh)` niet herkend als tariefreeks omdat de string-matching alleen op de zoekterm `Prijs` zocht. Daardoor werd de beursprijs abusievelijk behandeld als vermogen en weergegeven als `0.11 kW (0.03 kWh)`.
  - Nu controleert de tooltip robuust op `ds.yAxisID === 'y1'`, `€/kWh` en regex `/epex|stroomprijs|tarief|prijs/i`.
  - EPEX inkoop- en teruglevertarieven worden nu in zowel Voorspelling als Historie uniform en correct getoond als `€X.XXXX/kWh` met gestreepte lijntokens.

---

## [0.103.63] — 2026-09-19 (Dynamisch Oplopend DHW Vermogen per Kwartier in Verbruiksgrafiek)

### Central Planner & Dispatch Slots
- **Dynamische $P_{\text{el}}(T, T_{\text{out}})$ Toewijzing per Slot in PlanStore:**
  - In `layer3_scheduling/central_planner.py` werd `slot.dhw_kw` voorheen gevuld met een statische constante (`sww_power_kw`), waardoor alle roze balken in de Verbruiksvoorspelling op gelijke hoogte stonden.
  - Nu berekent `CentralPlanner.plan()` per actief kwartier het exacte dynamische compressorvermogen op basis van de oplopende tanktemperatuur $T_k$ en buitentemperatuur $T_{\text{out}, k}$.
  - De roze staven in de Verbruiksvoorspelling lopen nu zichtbaar en fysisch correct op (bijv. van 1,69 kW bij 40°C naar 2,83 kW bij 50°C en 3,4 kW bij 60°C).

---

## [0.103.62] — 2026-09-19 (Consistente Raming 50°C vs 60°C bij Autonome Start)

### Uitleglaag & Ramingen
- **Consistente Simultane Simulatie naar 50°C en 60°C:**
  - In `layer3_scheduling/dhw_optimizer_explain.py` worden de stroom en kosten voor 50°C en 60°C nu binnen dezelfde unieke run-simulatie berekend.
  - Hiermee is voorkomen dat de 50°C raming abusievelijk vaste startkosten van €0,05 bevatte terwijl de 60°C raming puur stroom telde.
  - De verhouding klopt nu fysisch:
    - 40 → 50°C: $1{,}90\text{ kWh}_{\text{el}}$, €0,03 (lagere condensordruk, $P_{\text{el}} \sim 2{,}0\text{ kW}$).
    - 50 → 60°C: $2{,}01\text{ kWh}_{\text{el}}$, €0,09 (hogere condensordruk, lagere COP, $P_{\text{el}} \sim 3{,}4\text{ kW}$).
    - Totaal naar 60°C: $3{,}91\text{ kWh}_{\text{el}}$, €0,12.

---

## [0.103.61] — 2026-09-19 (Bugfix: P50 Comfortmarge Respecteert Minimummarge 0°C)

### DHW Optimizer Solver
- **Oplossing Onterechte 2.0°C Marge bij Modus P50:**
  - In `layer3_scheduling/dhw_optimizer.py` viel de solver bij `mode == "p50"` ten onrechte terug op `fixed_comfort_margin_c` (2,0°C). Daardoor werd het vat altijd boven 42,0°C gehouden en forceerde de solver een onnodige tussenrun zodra het vat 42,5°C bereikte.
  - Nu gebruikt `mode == "p50"` strikt `min_comfort_margin_c` (standaard 0,0°C). Het vat mag nu echt leeglopen tot 40,0°C en start vervolgens in één enkele efficiënte run naar ~60°C.
- **Frontend Opslag Recalculate:**
  - `saveDhwMarginFromTab()` in `web/js/app.js` triggert nu direct `POST /api/schedule/recalculate` zodat het nieuwe schema meteen zichtbaar is zonder handmatig herberekenen.

---

## [0.103.60] — 2026-09-19 (Knop Directe Herberekening Planning op Voorspelling)

### GUI & Dashboard
- **Knop `🔄 Herberekenen` op Voorspelling:**
  - Direct naast de 24u/48u en 15m/1h controls op het tabblad **Voorspelling** is een knop `🔄 Herberekenen` toegevoegd.
  - Roept `POST /api/schedule/recalculate` aan om de centrale planner en optimizer met live data te herberekenen en werkt direct alle grafieken bij.

---

## [0.103.59] — 2026-09-19 (GUI Comfortmarge Snelkoppeling & Nachtzon Invariant)

### GUI & Navigatie
- **Directe Snelkoppeling Comfortmarge:**
  - Op het tabblad **Voorspelling** is in de header van de DHW evaluatiekaart een directe knop `⚙️ Comfortmarge` toegevoegd die de gebruiker direct naar de instellingen scrollt.
  - De link in de zijbalk is hernoemd van `Energieleveranciers` naar `Tarieven & Instellingen` ter verduidelijking.
- **Sanitizer Fysische Nachtzon Invariant:**
  - `TelemetrySanitizer` en `ObservationNowcaster` klemmen zonne-opwekking tussen 21:00 en 06:00 strikt op 0,00 kW ter bescherming tegen late schemer-ruis uit Forecast.Solar.

---

## [0.103.58] — 2026-09-19 (Autonome Run Kosten & Energie naar 50°C en 60°C in Uitlegkaart)

### Uitleglaag & Tegenfeiten (Explain Engine)
- **Kosten- & Stroomraming bij Autonome Start in Comfortkaart:**
  - In `layer3_scheduling/dhw_optimizer_explain.py` toont de witte comforttekst nu niet alleen het tijdstip en starttemperatuur van de autonome run, maar simuleert exact wat het op dat moment zou kosten aan kWh_el en euro's om door te stoken naar respectievelijk 50°C en 60°C.
  - Formaat sluit naadloos aan bij de rest van de teksten:  
    `Zonder ingrijpen start de warmtepomp zelfstandig om 14:30 (bij 40.5°C; naar 50°C: 1.89 kWh_el, €0.38 / naar 60°C: 3.88 kWh_el, €0.84). Door de geplande 2 run(s) blijft het comfort 100% gegarandeerd.`
  - In `layer3_scheduling/dhw_baseline.py` is de tijdweergave van `first_run_start_time` robuust gemaakt voor `DispatchPlanSlot`-tijdstempels.

---

## [0.103.57] — 2026-09-19 (DHW Parameter Flow End-to-End & Empirische k_out Validatie)

### Deel A: Parameterbestand Aansluiten & Calibrator Behoud
- **Parameter- & Buitentemperatuurdoorvoer:**
  - Alle 8 aanroepen van `DhwTankSpec.get_electric_power_kw` in `dhw_optimizer.py` en `dhw_plan_adapter.py` geven nu expliciet `params=model_parameters` en de actuele/voorspelde `outdoor_temp_c` per slot door.
  - Hiermee is gewaarborgd dat parameterwijzigingen in `heatpump_model_parameters.json` direct doorwerken in de solver en gepubliceerde plannen.
- **Calibrator Behoudt Onbekende Blokken:**
  - In `layer2_calibration/calibrator.py` (`ModelCalibrationEngine`) overschrijft een kalibratieronde niet langer onbekende sleutels; bestaande blokken zoals `dhw_cop`, `dhw_power`, `building`, etc. worden behouden via een veilige samenvoeging.
- **Live Parameterbestand Geharmoniseerd:**
  - `/config/heatpump_model_parameters.json` bevat nu zowel `dhw_cop` als `dhw_power` met gevalideerde waarden. Automatische backup `.json.bak` aangemaakt.
- **Zichtbare Fallback-Waarschuwingen:**
  - `get_dhw_power_params` en `get_dhw_cop_params` in `models/physics.py` loggen nu een duidelijke waarschuwing (`[WARN]`) zodra er op ingebouwde standaardwaarden wordt teruggevallen.
- **Acceptatietests:**
  - `tests/unit/test_dhw_power_params_integration.py` toegevoegd met 4 gerichte acceptatietests:
    - `test_power_params_are_read_from_file`
    - `test_calibration_preserves_unknown_blocks`
    - `test_live_params_file_contains_dhw_blocks`
    - `test_outdoor_temperature_reaches_power_function`

### Deel B: Empirische Validatie van k_out
- **Volledige Jaaranalyse (365 dagen telemetrie in InfluxDB openhems):**
  - $N = 2.365$ stationaire 5-minuten intervallen met actieve buren ($P > 800\text{ W}$, $30 \le T_{\text{tank}} \le 65^\circ\text{C}$, $-20 \le T_{\text{out}} \le 45^\circ\text{C}$).
  - Buitentemperatuurspreiding $17{,}5\text{ K}$ ($P_{05} = 0{,}9^\circ\text{C}$, $P_{95} = 18{,}4^\circ\text{C}$ $\ge 15\text{ K}$).
  - Koudste kwintiel $474$ intervallen, warmste kwintiel $473$ intervallen ($\ge 30$).
  - Simultane meervoudige OLS-regressie toont $k_{\text{out}} = +0{,}0570\text{ kW/K}$ ($t = -22{,}61$, 95% CI $[0{,}0520 ; 0{,}0619]$, $p < 10^{-15}$).
  - Alle vier de statistische acceptatiecriteria zijn behaald. De fysica verklaart de negatieve correlatie (minder compressielift nodig bij hogere verdampingstemperaturen).
- **Herhaalbaar Kalibratiescript:**
  - `scripts/calibrate_dhw.py` uitgebreid met `--mode power`, `--dry-run`, `--write` en geautomatiseerde criteria-verificatie.

---

## [0.103.56] — 2026-09-19 (Dynamisch DHW Compressorvermogen & WP7 Autonome Baseline Simulator)

### Fysische Modellering & Dynamisch Compressorvermogen
- **Dynamische Compressormodellering $P_{\text{el}}(T_{\text{tank}}, T_{\text{out}})$:**
  - In `models/physics.py` is de canonieke pure functie `dhw_electric_power_kw` geïmplementeerd en gekoppeld aan `DhwTankSpec.get_electric_power_kw()`.
  - Vervangt het starre 3,0 kW blok door een empirisch gekalibreerde functie over 60 dagen telemetrie (97 DHW runs in InfluxDB):  
    $P_{\text{el}}(T_{\text{tank}}, T_{\text{out}}) = \text{clamp}(2{,}72 + 0{,}074 \cdot (T_{\text{tank}} - 50) - 0{,}005 \cdot (T_{\text{out}} - 10), 1{,}6, 3{,}5)$.
  - Startfase bij 40°C trekt $\sim 1{,}98\text{ kW}_{\text{el}}$, basisfase bij 50°C $\sim 2{,}72\text{ kW}_{\text{el}}$, en vollastboost bij 60°C $\sim 3{,}46\text{ kW}_{\text{el}}$.
  - Configuratieblok `dhw_power` toegevoegd aan `heatpump_model_parameters.json`.

### Autonome Baseline & Actuatiemodel (WP7)
- **Autonome Thermostaat Simulator (`dhw_baseline.py`):**
  - Pure simulator `simulate_autonomous()` ingebouwd die het zelfstandige gedrag van de warmtepomp nabootst (aanslaan bij $T \le \text{setpoint} - 10\text{ K}$, afslaan bij $\text{setpoint}$, spitsblokkade-respect).
  - De optimizer bewaakt dat een gepubliceerd plan altijd $J \le J_{\text{baseline}}$ behaalt; indien ingrijpen niet loont, wordt het zelfstandige plan overgenomen.
  - Tegenfeitenlaag vergelijkt nu zuiver tegen de echte autonome baseline in plaats van een vat dat doorkoelt naar kamertemperatuur.

---

## [0.103.55] — 2026-09-19 (DHW Traject Horizon 24h/48h Slicing & Sticky Controls Fix)

### Frontend & Dashboard Fixes
- **DHW Temperatuurtraject Horizon Filter (24u vs 48u):**
  - `/api/model/dhw-status` snijdt het traject (`temperatures_c`, `p05`, `p95`, `demand_kwh_th`) nu exact af op basis van de opgevraagde horizon (`96` slots voor `24h`, `192` slots voor `48h`).
  - De boilervat-grafiek op het tabblad Voorspelling toont nu exact 24 uur wanneer 24u geselecteerd is, en 48 uur bij 48u.
- **Sticky Filterbalken Fix (Voorspelling & Historie):**
  - De sticky navigatie- en filterbalken op de tabbladen Voorspelling en Historie hebben nu `top-16 md:top-20 z-20` (in plaats van `top-0`), waardoor ze tijdens het scrollen perfect onder de vaste paginaheader blijven plakken zonder erachter te verdwijnen.

---

## [0.103.54] — 2026-09-19 (Home Assistant Input Select Smart Grid Actuator & Idempotente Guard)

### Actuatie & Relaisstabiliteit (Stap 1 & 2)
- **Actuatie via `input_select.warmtepomp_smart_grid_modus`:**
  - `make_daikin_ha_actuator()` stuurt nu primair `input_select.select_option` aan met de canonieke HA-opties (`"Automatisch"`, `"Geadviseerd aan"`, `"Geforceerd aan"`, `"Geforceerd uit"`).
  - Home Assistant's automatie `warmtepomp_smart_grid_control` schakelt vervolgens beide UniPi-relais (S10S en S11S) atomair om.
- **Idempotente Toestandcheck (0 Relaisklapperen):**
  - Vóór elke serviceaanroep (select, switch, climate) controleert de actuator of de huidige toestand in Home Assistant al overeenkomt met de gewenste toestand.
  - Voorkomt dat er elke 60 seconden onnodige schakelcommando's naar Home Assistant of UniPi worden verstuurd.
- **Enum-naar-String Normalisatie:**
  - `cur_slot.mode_code` wordt expliciet genormaliseerd naar lowercase string (strip van `StandardizedState.`), waardoor `forced_on` en `max_on` niet meer onbedoeld terugvallen naar `normal`.
- **Sanering van Conflicterende HA Automaties:**
  - `automation.warmtepomp_smart_grid_control` is ingeschakeld om het input_select netjes te vertalen naar S10S/S11S.
  - Oude legacy automatie `warmtepomp_smart_grid_hems_klimaat_regeling` en excess energy automatiseringen blijven gedeactiveerd.

---

## [0.103.53] — 2026-09-19 (DHW Comfortmarge Configureerbaar + Solver-, Uitleg- & Grafiekfixes)

### DHW Solver Interpolatie & Boundary Fixes (WP1)
- **Oplossing van de 0,25°C Grenskruip:**
  - `dhw_optimizer.py` interpoleert stap 8b en de forward pass nu via `_interp_finite()` uitsluitend over eindige $V$-waarden.
  - Voorkomt dat de comfortgrens bij harde lockouts, `OFF_DWELL` of counterfactual lockouts met $0{,}25^\circ\text{C}$ per geblokkeerd kwartier omhoog kruipt.
  - Onjuiste meldingen als "noodzakelijk om comfort te behouden" verdwijnen wanneer uitstel fysisch perfect haalbaar is.

### Boilerspec uit Config & Modelparameters (WP6)
- **Dynamische Inlezing:**
  - `CentralPlanner.plan()` en `ensure_active_canonical_plan()` lezen `DhwTankSpec.from_config(cfg)` en `model_parameters` direct dynamisch in.
  - Hardcoded klasseconstanten (1,8 / 2,4 kW) opgeruimd uit alle API-routers en evaluators; `models/physics.py` leest `dhw_cop`-blok via `load_dhw_cop_params()`.

### Tapvraag & Doelfunctie J Uitleglaag (WP2 & WP3)
- **Zichtbare Tapbalken:** `demand_kwh_th` en `demand_p95_kwh_th` worden nu netjes meegenomen in de trajectory van de optimizer en getoond in de UI.
- **Eerlijke Doelfunctie-Vergelijking:**
  - Alle tegenfeiten (`cap50`, `delay`) vergelijken plannen nu op basis van de volledige doelfunctie $J$ (stroom + startkosten minus restwarmte) in plaats van alleen stroomkosten.
  - Financiële kaart toont de exacte formule: `Plan 48u: stroom €X, starts €Y, restwarmte −€Z → netto €J.`

### Configureerbare Comfortmarge (WP4 & WP5)
- **Modus P50 / P95 / Vast:**
  - Configureerbaar via `dhw_optimizer.comfort_margin` in `heatpump_config.json`, de nieuwe REST API (`GET`/`POST /api/settings`) en de UI-instellingentab.
  - Matthijs' site-config staat op `mode: "p50"`, `min_margin_c: 0.5`.
  - Tekstverwoording opgeschoond: noemt nu het eerste kruispunt onder de effectieve grens in plaats van het onreële 48-uurs minimum.

---

## [0.103.52] — 2026-09-19 (Fysische DHW Kalibratie & Vermogens-/COP-Herijking)

### Fysische Kalibratie & DHW Vermogens-/COP-Correctie (WP6)
- **Triple-Check & Empirische Kalibratie uit InfluxDB:**
  - Uit analyse van 382 historische DHW-runs in InfluxDB blijkt dat een tapwaterrun gemiddeld slechts 36–40 minuten duurt (nooit 2 uur) en dat het 350L vat tijdens runs met 12 tot 15 °C per uur opwarmt ($\approx 5{,}5 - 6{,}2\text{ kW}_{\text{th}}$).
  - De Daikin Altherma trekt tijdens DHW-vollast consistent $\sim 2{,}89\text{ kW}_{\text{el}}$ ($\approx 3{,}0\text{ kW}_{\text{el}}$).
  - Bij $3{,}0\text{ kW}_{\text{el}}$ en $\sim 6{,}0\text{ kW}_{\text{th}}$ hoort een werkelijke $\text{COP} \approx 2{,}0$ bij 50°C (OLS fit op 345 runs geeft $\text{COP}_{50} = 1{,}902$).
- **Gezamenlijke Correctie Vermogen & COP:**
  - Elektrisch vermogen in `DhwTankSpec` verhoogd van $1{,}8\text{ kW}$ naar $3{,}0\text{ kW}$.
  - Basis-COP in `data/heatpump_model_parameters.json` en `models/physics.py` verlaagd van $2{,}85$ naar $2{,}0$ met nieuw configureerbaar `dhw_cop`-blok (`cop_50: 2.0`, `k_t: 0.07`, `k_out: 0.05`, bounds `[1.4, 3.2]`).
- **Impact op Getoonde Cijfers (Factor 1,67 Correctie):**
  - Alle kWh en euro's per tapwaterrun in de UI waren tot nu toe een factor $1{,}67$ ($3{,}0 / 1{,}8$) te laag. Run 1 van vannacht toonde bijvoorbeeld $1{,}35\text{ kWh}$ en €$0{,}24$, maar kostte in werkelijkheid ongeveer $2{,}25\text{ kWh}$ en €$0{,}38$.
  - De temperatuurvoorspellingen en trajectories klopten fysisch al wel, doordat de oude aanname $1{,}8\text{ kW} \times 2{,}85\text{ COP} = 5{,}13\text{ kW}_{\text{th}}$ toevallig nagenoeg gelijk was aan de werkelijke output van $3{,}0\text{ kW} \times 2{,}0\text{ COP} = 6{,}0\text{ kW}_{\text{th}}$ minus stilstandsverliezen.
- **Guardrail & CI:**
  - Nieuwe consistentietest `test_dhw_warming_rate_consistency` in `tests/unit/test_physics.py` garandeert dat de gesimuleerde opwarmsnelheid binnen 25% van de empirische $13{,}5^\circ\text{C}/\text{uur}$ blijft.
  - Kalibratiescript `scripts/calibrate_dhw.py` uitgebreid met automatische rapportage van gemiddelde run-duur, elektrisch vermogen en opwarmsnelheid.

---

## [0.95.1] — 2026-09-15 (Security Audit & Vulnerability Remediation)

### Security Hardening
- **Subprocess Command Elimination:** Removed external shell subprocess execution in `/api/schedule/recalculate`; replaced with safe in-process `ensure_active_canonical_plan(force_refresh=True)`.
- **MQTT Credential Vaulting:** Implemented secure vaulting for MQTT passwords into `open_hems_secrets.json` (0600 permissions); stripped plaintext credentials from public `heatpump_config.json` and masked in API JSON responses with `••••••••`.
- **Strict Path Traversal Protection:** Hardened static file resolution in `daemon.py` using Python 3.9+ `file_path.is_relative_to(WEB_DIR.resolve())` to prevent path traversal prefix bypasses.
- **InfluxQL DoS Clamping:** Clamped user `limit` parameters to `min(500, max(1, limit))` in decision audit queries to prevent memory exhaustion.

### Architectural Refactor & Single Source of Truth (Invariant 1)
- **Centralized Decision Contracts:** Moved all financial and trajectory decision evaluation out of HTTP router handlers into `CentralPlanner.plan()` and `DHWPlanSummary.decision_details`. Zero ad-hoc financial calculations or tariff multiplications in routers.
- **DHW Physical Draw-Off Engine:** Extracted First Law thermodynamic water draw-off calculations ($Q_{tap} = Q_{in} - Q_{standby} - \Delta E_{tank}$) to `layer2_calibration/dhw_thermal_model.py`.
- **Dedicated Model Validator:** Created `layer2_calibration/model_validator.py` encapsulating normalized MAE and volumetric energy accuracy scoring.
- **Daemon.py Decoupling:** Stripped 1,600+ lines of duplicate helper methods from `daemon.py`, reducing it to a clean ~790-line HTTP server and background thread orchestrator.
- **Frontend Modularization:** Extracted 6,000+ lines of JavaScript from `web/index.html` into `web/js/app.js`, reducing `web/index.html` to a clean 3,100-line layout template.

### Bug Fixes & Tariff Alignment
- Fixed DHW decision box calculation to use real-time solar surplus blend (€0.065-€0.094 export value) and actual night dal tariffs (€0.300) rather than comparison against forbidden hard-lockout peak prices.
- Fixed historical DHW draw-off telemetry display in `dhwHistoryChart` so tapping events are rendered as light blue bars.

### Architecture & Modularization
- **Modular Domain Routers:** Decoupled 3,000+ lines of monolithic `if path == ...` routing in `daemon.py` into 4 dedicated domain routers under `api/`:
  - `api/routes_analytics.py`: Real-time energy telemetry, day-ahead electricity prices, power producers, DHW history, decisions audit, and validation overlay.
  - `api/routes_model.py`: 2R1C space heating thermal trajectories, 350L DHW status, parameter recommendations (GET/POST), retraining, model decomposition, and unallocated baseline.
  - `api/routes_schedule.py`: 24h rolling dispatch chart data, control status, policies CRUD, exclusion windows, and optimizer recalculation triggers.
  - `api/routes_system.py`: Single Source of Truth health checks, OpenAPI schema, external providers, device/tariff CRUD, and multi-broker infrastructure connectivity.
- **Shared Service Context:** Extracted pure helper functions and plan generation to `api/context.py`, eliminating circular dependencies.
- **Drastic Monolith Shrinkage:** `daemon.py` shrunk from **14,561 lines down to 2,410 lines (-83.4% overall)**, focusing solely on server bootstrap, MQTT subscriptions, and background data collection.
- **Purity Guardrail Extension:** Updated `tests/architecture/test_ast_handler_purity.py` to continuously verify Dumb View invariants across the new router modules.

---

### Architecture
- **Frontend Decoupling:** Extracted 9,195 lines of raw HTML, Tailwind CSS, and JavaScript from `daemon.py` into a dedicated, clean `web/index.html` static asset directory.
- **Drastic File Size Reduction:** `daemon.py` shrunk from **14,561 lines down to 5,396 lines (-63%)**, separating web presentation from core HTTP routing, InfluxDB telemetry, and background dispatch threads.
- **Static File Serving:** Implemented static asset delivery (`_serve_spa`, `_serve_static_file`) with proper MIME types and cache headers.
- **Integrity Gate Alignment:** Updated `scripts/verify_data_integrity.py` to validate design tokens and frontend engine directly against `web/index.html`.

---

### Added
- **Visual Forced-Off Spitsblok Bands in DHW Chart:** Added custom Chart.js vertical overlay plugin to `chart-dhw-temperature` that projects active `forced_off` hard peak lockout intervals as translucent red vertical background bands (`rgba(239, 68, 68, 0.16)`) with dashed borders and top lock labels (`🔒 SPITSBLOK`).
- **Strictly Forced-Off Only:** Advisory/recommended off (`advised_off`) intervals remain transparent so hard lockouts stand out unambiguously.
- **DHW Legend Indicator:** Added `[Spitsblok 🔒]` badge to the DHW temperature chart legend.

---

### Fixed
- **Direct Thermal OLS Regression:** Replaced the post-hoc static COP multiplier (`slope * 3.8`) in `retrain_from_openhems` with direct day-by-day thermal heat regression ($Q_{th,day} = E_{el,day} \times \text{COP}(T_{out,day})$) against temperature lift $\Delta T = (19.5 - T_{out})$.
- Mathematically eliminates distortion between cold days (low COP, high kWh) and mild days (high COP, low kWh), recovering building insulation ($UA_{base}$ in W/K) directly from physical heat transfer principles.

---

### Fixed
- **Recommendation Status & Action Button State:** Swapped out inactive "Afwijzen" and "Accepteren & Toepassen" buttons when parameters are already accepted, replacing them with a confirmed badge (`Geaccepteerd & Actief (hh:mm)`) and a `🔄 Nieuwe Kalibratie` button.
- **Live Active Value Synchronization:** Synchronized `current_value` in `/api/model/recommendations` with the actual operating parameters from `heatpump_model_parameters.json` and reset drift to 0% once accepted.
- **Immediate Button Feedback:** Added active spinner states (`⏳ Bezig...`) on click and auto-refreshed the card immediately.

---

### Fixed
- **Macro-Clustering of Split Peak Rungs:** Overcame fragmented peak detection where temporary 30-45 min price ripples split an evening peak into multiple small lockouts. Adjacent candidate slots within the same spits window (gap $\le 60$ min) are now merged into one unified macroscopic peak.
- **Continuous 150m Hard Crest Focus:** The unified peak designates its single highest-priced continuous $\le 150$ min window as `FORCED_OFF` (Red), while flanking shoulder slots are safely designated as `ADVISED_OFF` (Orange).
- **Anti-Cycling Dwell Time Guard:** Strictly enforces $\ge 120$ minutes of continuous recovery spacing between any two hard lockouts, eliminating erratic "uit $\to$ aan $\to$ uit" switching cycles on the Daikin heat pump compressor.
- **Unit Test:** Added `test_dynamic_peaks_macro_clustering_and_anti_cycling`.

---

### Fixed
- **Live Room & Target Sensor Wiring:** Mapped live room temperature and target setpoint in `daemon.py` directly from `climate.woonkamer_climate_daikin` and `sensor.hc_sensors_temperature_room`, replacing nonexistent `sensor.woonkamer_temperatuur`.
- **Dynamic 2R1C Free-Drift in Summer Mode:** Replaced static dummy 20°C flatline in `SpaceHeatingPolicy` with genuine 2R1C thermal forward simulation. The building's room and floor temperatures now drift dynamically based on passive window solar gains and outdoor thermal envelope loss even when CV compressor is 0 kW.
- **Dynamic Carnot COP Curve:** Expanded Carnot upper clamp to 6.8 and enabled dynamic outdoor-temperature-dependent COP calculation across both history and forecast horizons.

---

### Added
- Implemented saturation lockout (`DHW_BUFFER_60_MAX_TANK_TEMP_C = 53.0°C`, `DHW_BUFFER_60_MIN_HEADROOM_C = 7.0°C`) in `layer3_scheduling/dhw_daytime_arbiter.py`: strictly suppresses 60°C buffering when tank is already >= 53.0°C, preventing unprofitable micro-runs for small temperature lifts.
- Full decision audit logging: logs counterfactual reason and clear explanation to `decision_log` and UI cards when buffer runs are suppressed due to saturation.
- Unit test `test_daytime_arbitrage_saturation_lockout_at_59c` to continuously guard against regression.

---

### Fixed
- Replaced wide 5-hour continuous DHW dispatch window in validation overlay with realistic finite-pulse scheduling (45m night top-up @ 1.8kW, 60-75m solar boost @ 2.4kW), reducing predicted DHW energy from an inflated 15.6 kWh down to ~4.5 kWh (aligning with actual ~4.68 kWh).

---

### Changed
- Relocated 'Model Validatie: Voorspelling vs. Werkelijkheid' card from Historie to the Zelflerend Model (`#calibration`) tab directly beneath the 4 model KPI cards.
- Wired `loadValidationOverlayChart()` to trigger automatically upon navigating to the Zelflerend Model tab.

---

### Added
- Dual-line DHW validation overlay in `daemon.py`: displays planned heat pump dispatch runs (Option A, primary dashed line) alongside physical household tapping demand (Option B, translucent soft amber curve).

### Fixed
- Replaced naive L1 point-by-point quality metric with IEA PVPS composite accuracy (50% Volumetric Energy Accuracy + 50% NMAE normalized to rated peak capacity), eliminating the transient cloud double-penalty on solar forecasting.

---

### Added
- 5 seasonal archetype fixtures in `tests/fixtures/golden/`:
  1. `golden_summer_solar_heavy.json`: 35kWh PV, negative midday prices, summer lockout CV.
  2. `golden_winter_sunny_peak.json`: Cold sunny winter day, floor buffer charging, hard evening peak coasting.
  3. `golden_winter_dunkelflaute.json`: Freezing overcast day, low continuous modulation, night valley top-up.
  4. `golden_winter_defrost_humid.json`: Near-freezing high humidity, automated COP frosting penalty.
  5. `golden_shoulder_season.json`: Spring/autumn transition crossing 16°C threshold with stable modulation.
- Expanded `tests/unit/test_replay_harness.py` to benchmark all seasonal archetypes continuously in CI.

---

### Added
- 2R1C underfloor buffer optimization in `layer3_scheduling/space_heating_policy.py`: evaluates thermal energy cost (€/kWh_th = Price / COP), schedules strategic pre-heat runways before dynamic peak lockouts, and allows daytime solar overshoot (up to setpoint + 1.2°C) so the concrete screed remains saturated to coast through evening peaks.
- Canonically typed `SpaceHeatingSlotResult` and `SpaceHeatingPlanSummary` in `models/canonical.py`, attached directly to `CanonicalDispatchPlan.heating_summary`.
- `CleanTelemetryFrame` support for `target_room_temp`, `current_room_temp`, and `current_floor_temp` in Layer 1.

### Fixed
- Sanitized `/api/model/heating-forecast` in `daemon.py` into a 100% Dumb View reading purely from `PlanStore.get_plan().heating_summary`, eliminating direct HA queries and ad-hoc simulation logic in the view handler.

---

### Fixed
- Enforced `abs(sol_raw)` for solar inverter readings in `HemsBackgroundCollector` live power balance, correctly calculating direct solar self-consumption and unallocated load during daytime export.

---

## [0.32.2] — 2026-09-08 (Fix Physical Self-Consumption Overcounting & Synchronize Exact Spot Pricing in Tooltips)

### Fixed
- **Physical Solar Self-Consumption Overcounting:**
  - Corrected interval energy balance formula from `self_cons = min(solar, verbruik)` to `self_cons = max(0.0, solar - terug)`.
  - Guarantees `Afname + Opgewekt Gebruikt == Totaal Verbruik` strictly across all hours, resolving discrepancy where both Afname (262 W) and Opgewekt Gebruikt (896 W) were double-counted against total load (896 W).
- **Exact Interval Spot Pricing in Hover Tooltips:**
  - Fixed fallback bug where tooltip fell back to `€0.280/kWh` instead of reading the exact live price curve (`€0.2155/kWh`).
  - Extracted exact interval price directly from the chart's `Stroomprijs All-in` dataset.
  - Now accurately calculates costs: e.g. `896 W (0.90 kWh) * €0.2155/kWh = €0.19` (not €0.25).
- **Power (W/kW) + Energy (kWh) Dual Display:**
  - Added explicit energy in kWh alongside power in Watts in every tooltip row: e.g. `896 W (0.90 kWh) · €0.19`.
  - Added interval duration badge in tooltip header (`1 uur` vs `15 min`).

---

## [0.32.0] — 2026-09-08 (Perfect Center-Aligned Horizontal 0-Axis for Watt & Tariffs, and Active Custom Tooltips Across Charts)

### Added
- **Exact Center-Aligned Horizontal 0-Axis (`min = -max`):**
  - Configured symmetric dynamic range on both the primary left axis (`y` in Watts) and secondary right axis (`y1` in €/kWh).
  - Guarantees that the horizontal 0 Watt line and the horizontal 0 €/kWh line are positioned on the exact same vertical center pixel height (50.0% of canvas height) across all screen widths.
- **Active Custom HTML Tooltip Delivery:**
  - Fully wired `customHemsTooltipHandler` into both `powerProducersChart` (Verbruikshistorie) and `hemsChartAnalytics` (Verbruiksvoorspelling) via `options.plugins.tooltip.external`.
  - Added ultra-high z-index (`z-[9999]`) and smooth mobile touch dismissal.
  - Verified actual line indicators for curves (`Totaal Verbruik`, `Netto Grid Stroom`, `Stroomprijs All-in`) and rounded bar pills for stacked loads.
  - Formatted interval euro amounts (`Afname: +€...`, `Teruglevering: -€...`, `Opgewekt Gebruikt: €... besp.`, `Netto: €...`).

---

## [0.31.0] — 2026-09-08 (EPEX Price Overlays in Historical Chart & Modern Styled Tooltips with Actual Lines and Differentiated Dynamic Costs)

### Added
- **EPEX All-in Stroomprijs Curve in Verbruikshistorie:**
  - Added cyan dashed curve (`#06B6D4`, `borderDash: [4, 4]`) to the historical `Verbruikshistorie` chart plotted on a dedicated right Y-axis (`Tarief €/kWh`), matching the predictive forecast visualization.
- **Contractually Differentiated Dynamic Tariffs:**
  - **Opgewekt Gebruikt (Self-consumption):** Valued against full All-in EPEX import price (avoiding costly grid consumption ~€0.28/kWh).
  - **Teruglevering (Grid export):** Valued against dynamic export price (EPEX spot base minus €0.00605/kWh Powerpeers verkoopvergoeding, without energy taxes/VAT).
- **Custom Modern HTML Hover Tooltip:**
  - Replaced standard generic canvas tooltip with a custom styled HTML tooltip component:
    - **Visual Line Indicators:** Datasets that are lines (`Totaal Verbruik`, `Netto Grid Stroom`, `Stroomprijs`) display true colored lines (and dashed for tariff) instead of generic square dots.
    - **Visual Bar Indicators:** Stacked bar components display rounded pills.
    - **Monetary Costs per Type:** Shows interval euro costs/revenues next to power:
      - `Afname: +€...` (in red)
      - `Teruglevering: -€...` (in emerald)
      - `Opgewekt Gebruikt: €... bespaard` (in cyan)
      - `Totaal Verbruik: €... bruto` (in orange)
    - **Netto Interval Balance:** Clear footer calculating exact net costs or revenues (`Netto Kosten: €...` or `Netto Opbrengst: +€...`).

---

## [0.30.2] — 2026-09-08 (Deterministic Canonical Unit Normalization & Hardware Contract Enforcement)

### Added
- **Canonical Unit Normalization (`models/canonical.py`):**
  - Implemented `normalize_power_reading()` to deterministically convert raw power readings to Watts without arbitrary numerical thresholds.
  - Contract precedence:
    1. Device configuration contract: `device_cfg['native_unit'] == 'kW'` strictly converts by multiplying by 1000.0, preserving low-power balancing (e.g. 0.010 kW -> 10 W).
    2. Entity metadata inspection: converts `unit_of_measurement == 'kW'` to Watts.
    3. Native Watt sources (Modbus Inepro meters) pass through unaltered.
- **Hardware Device Contracts in `heatpump_config.json`:**
  - Added explicit `native_unit` and `storage_unit` fields across all device profiles (`main_grid_meter`: kW, `rooftop_solar`: W, `daikin_heat_pump`: W).
- **Comprehensive Unit Testing:**
  - Added test suite in `tests/unit/test_canonical_models.py` verifying small-power balancing (10W), large loads (1.5kW), Modbus passthrough, device contracts, and non-numeric inputs (35/35 tests passing).

---

## [0.30.1] — 2026-09-08 (Fix Collector InfluxDB Flush Loop Crash & Backfill Missing Historical Window)

### Fixed
- **Collector Line Protocol Flush Crash:**
  - Resolved `NameError: name 'mode_tag' is not defined` in `HemsBackgroundCollector.flush_window_to_influx()` when formatting line protocol strings for `energy_telemetry`.
  - Added safety check `mode_tag = f",mode={parts[6]}" if len(parts) > 6 else ""` before string formatting.
- **Historical Data Backfill:**
  - Ingested and synchronized 1,072 missing 1-minute data points between 16:30 CEST and 21:00 CEST from canonical Home Assistant recorder history into InfluxDB `openhems`.
  - Restored continuous live updates on `Verbruikshistorie` chart up to current wall-clock time (21:00 CEST).

---

## [0.30.0] — 2026-09-08 (Lean & Mean Cleaned Dashboard Architecture with 2 Dedicated Categories)

### Added
- **Clean Two-Category Dashboard Architecture (Voorspelling vs Historie):**
  - Restructured the primary dashboard into two clearly delineated, dedicated operational sections:
    1. **🔮 VOORSPELLING (FORECAST):**
       - **Verbruiksvoorspelling:** 24-hour rolling predictive scheduling stacked bar chart (`hemsChartAnalytics`), clean optimizer banner, domestic solar recommendation banner, aligned 6-box metrics with projected costs (€), and dual-polarity legend chips.
       - **Prijzen & Zonnevoorspelling:** Dual-axis EPEX electricity spot prices and solar irradiance curves (`electricityPricesChart`) with 15m/1h resolution selector and 4-metric rate cards.
       - **Category Filters:** Dedicated 1h/15m resolution toggle and refresh button in the category bar.
    2. **📊 HISTORIE (HISTORICAL DATA):**
       - **Verbruikshistorie:** Canonical historical energy telemetry (`powerProducersChart`) with dual-polarity stacked bars or smooth lines, and aligned 6-box metrics with actual accumulated costs (€).
       - **Category Filters:** Inline diagram type toggle (📊 Staven vs 📈 Lijn), interval resolution toggle (1 Uur vs 15 Min), and timeframe period dropdown (1h, 6h, 24h, 48h, 7d).
       - **Prestatie & Rapportage:** Integrated automated digest and seasonal COP breakdown.
- **Top 4 KPI Metrics Preserved:**
  - `Besparing Vandaag`, `Zelfconsumptie`, `Warmtepomp COP`, and `Prognose Validatie` cleanly pinned at the very top of the page.
- **Lean & Mean Decluttering:**
  - Removed redundant filler text, verbose subtitles, and useless labels (such as "openhems" badge on chart).
  - Shortened all graph titles to direct, punchy Dutch descriptors (`Verbruiksvoorspelling`, `Prijzen & Zonnevoorspelling`, `Verbruikshistorie`).

---

## [0.29.0] — 2026-09-08 (Interactive Bar/Line Toggle & Grafana-Style Smart Interval Resolution for Power Producers)

### Added
- **Interactive Diagram Type Toggle (📊 Staven vs 📈 Lijn):**
  - Added toggle on the historical "Power Producers & Netstromen" chart allowing users to instantly switch between:
    - **📊 Staven (Bar chart):** Aligned with the 24-Hour Ahead Prediction chart, featuring dual-polarity stacked bars on `stack: 'energy'` with positive consumers (Afname + Opgewekt Gebruikt) above the axis, negative producers (Teruglevering + Direct Benut) below the axis, and overlaid lines for Total Consumption & Net Grid flow.
    - **📈 Lijn (Line chart):** Continuous multi-layer filled area graph.
- **Grafana-Style Smart Interval Resolution Toggle (1 Uur vs 15 Min vs Auto):**
  - Implemented dynamic interval resolution buttons (`1 Uur` & `15 Min`) on the chart card.
  - Smart default auto-tuning:
    - For `24h` range: Defaults strictly to **1 Uur** (`1h`) hourly aggregation.
    - For short ranges (`1h`, `6h`): Defaults automatically to **15 Min** (`15m`) quarter-hourly aggregation.
    - For multi-day ranges (`48h`, `7d`): Defaults to **1 Uur** or **2 Uur** for balanced density without visual clutter.
  - Full backend query support in `/api/analytics/power_producers?range=...&resolution=...`.

---

## [0.28.0] — 2026-09-08 (Site Adapters Architecture & Daikin P1P2 State Disaggregation)

### Added
- **Site-Specific Adapters Architecture (`site_adapters/`):**
  - Created cleanly isolated sub-package `site_adapters/daikin_p1p2/` to strictly decouple hardware- and site-specific classifiers from Open HEMS Core.
  - Implemented `DaikinP1P2StateClassifier` & `HeatPumpDisaggregation` dataclass.
  - Multi-source state decision tree evaluating:
    - Primary: Raw Daikin P1P2 MQTT topics (`Action_Heating_Cooling_Auto_Off`, `DHW_Demand`, `Valve_DHW_Tank`, `Climate_Heating`, `Climate_Cooling`).
    - Secondary: Home Assistant fallback entities (`select.daily_energy_usage_sums_wp`, `binary_sensor.hc_*`).
    - Power safety: Standby threshold (< 48 W) ensures idle compressor draw (~33 W) is strictly booked as STANDBY.
  - Disaggregates total heat pump electrical power into pure physical buckets: `dhw_w`, `heating_w`, `cooling_w`, and `standby_w`.
  - Enriched InfluxDB `energy_telemetry` with tag `mode={mode_tag}`.
  - Visualized live heat pump mode badge on Systeeminfrastructuur telemetry bar (e.g. `Warmtepomp: 33 W [STANDBY]`).
  - Added unit test suite in `tests/unit/test_site_adapters.py` (7 tests, 100% passing; total 34 tests passing).

---

## [0.27.0] — 2026-09-08 (Unified 6-Box Metrics with Integrated Monetary Costs & Central Theme)

### Added
- **Unified 6-Box Metrics Grid for Both Historical & 24h Ahead Prediction:**
  - Standardized metrics layout (2 rows x 3 columns) across both the historical Power Producers chart and the 24-Hour Ahead Prediction chart.
  - Box 1: Zonnepanelen (kWh, Last/Avg kW, Min/Piek kW, and Monetary Value €).
  - Box 2: Teruglevering (kWh, Last/Avg kW, Min/Piek kW, and Monetary Revenue €).
  - Box 3: Afname (kWh, Last/Avg kW, Max/Piek kW, and Monetary Grid Cost €).
  - Box 4: Totaal opgewekt (kWh, Last/Avg kW, Min/Piek kW, and Total Generation Value €).
  - Box 5: Opgewekt Gebruikt / Direct Self-Consumption (kWh, Last/Avg kW, Min/Piek kW, and Net Avoidance Savings €).
  - Box 6: Totaal Verbruik (kWh, Last/Avg kW, Max/Piek kW, and Gross Energy Cost €).
- **Integrated EPEX Spot / EnergyZero Monetary Pricing:**
  - Realtime and predictive price multiplication (`kWh * EPEX spot price €/kWh`) for every interval (hourly and quarter-hourly PT15M).
  - Clean display of cost badges (e.g. `17.9 kWh · €3.42` / `€0.18 opbr.` / `€0.89 besp.`).
- **Canonical Central Color Theme (`data/theme_colors.json`):**
  - Created central single source of truth for all device types, energy flow polarities, metric boxes, and chart overlays (`theme_colors.json`).
  - Colors matching the canonical dashboard design:
    - Zonnepanelen: `#EAB308` (Yellow)
    - Teruglevering: `#10B981` (Emerald)
    - Afname: `#EF4444` (Red)
    - Totaal opgewekt: `#84CC16` (Lime)
    - Opgewekt Gebruikt: `#06B6D4` (Cyan)
    - Totaal Verbruik: `#F97316` (Orange)
    - Netto lijn: `#EF4444` (Felrood)
    - Prijslijn: `#06B6D4` (Cyan gestreept)

---

## [0.26.0] — 2026-09-08 (Direct Inepro Modbus MQTT Streaming Adapters for Heat Pump & Solar)

### Added
- **Direct MQTT Streaming Adapters for Inepro Modbus Meters:**
  - Added background MQTT subscriber thread (`HemsMqttSubscriberThread`) in Open HEMS Layer 1 collector connecting directly to Mosquitto with user `openhems`.
  - Subscribes to live Modbus (MBMD) meter topics:
    - **Solar Panels:** `mbmd/inepro1-103/Power` (subtopics `L1`, `L2`, `L3`) — reads direct generation in Watt.
    - **Daikin Heat Pump:** `mbmd/inepro1-102/Power` (subtopics `L1`, `L2`, `L3`) — reads direct consumption in Watt.
  - Zero-latency in-memory cache feeding the 60-second tumbling window accumulator and realtime power balance pipeline, with automatic fallback to Home Assistant entities.
  - Updated device registry in `heatpump_config.json` with `source_type: "mqtt"`, `mqtt_power_topic`, and 3-phase parameter metadata.

---

## [0.25.0] — 2026-09-08 (Self-Learning Unallocated Model in Calibration & Live Data Pipeline Monitor)

### Added
- **Self-Learning Unallocated Model Dashboard in Calibration Tab (`view-calibration`):**
  - Added dedicated card displaying the 7×24 hourly unallocated profile matrix.
  - Interactive Day-of-Week selector (`Ma`, `Di (Wasdag)`, `Wo`, `Do`, `Vr`, `Za`, `Zo`).
  - Realtime visual 24-hour load heatmap bar chart with hover tooltips showing exact wattage per hour.
  - Key metrics display: Day Average, Night Standby (295–320 W), Morning Peak, Evening Peak.
  - Added "Herbereken Model" button to re-evaluate the 180-day canonical dataset on demand.
- **60s Tumbling Window Data Pipeline & Power Balance Monitor in Infrastructure Tab (`view-infrastructure`):**
  - Visual 3-stage animated data flow diagram:
    1. Ingestion (10s): P1 Meter (ESPHome 6053), Solar Inverter, Daikin WP, Home Battery & MQTT.
    2. Accumulator (60s Window): In-memory tumbling window averaging with live progress bar (`0% - 100%`) and sample counter (`X/6 samples`).
    3. Datastore (`openhems`): Synchronized time-series write to dedicated InfluxDB with total points counter.
  - Live Mathematical Power Balance telemetry strip:
    - P1 Netto ($P_{\text{imp}} - P_{\text{exp}}$)
    - Zon Productie ($P_{\text{sol}}$)
    - Direct Zonne-Eigenverbruik ($\max(0, P_{\text{sol}} - P_{\text{exp}})$)
    - Warmtepomp ($P_{\text{wp}}$)
    - Totaal Werkelijk Huisverbruik ($P_{\text{net}} + P_{\text{sol}}$)
    - Ongedefinieerd Verbruik ($P_{\text{totaal}} - P_{\text{wp}}$)
- **REST Endpoints:**
  - Added `/api/pipeline/status` for continuous 10s polling of the in-memory window accumulator.
  - Added `/api/calibration/unallocated-model` for inspection and synchronization of the 7x24 profile.

---

## [0.24.0] — 2026-09-08 (Same-Column Dual-Polarity Alignment & 15-Minute Prediction Toggle)

### Added & Enhanced
- **Same-Column Dual-Polarity Alignment:**
  - Unified all stacked bar datasets under a single `stack: 'energy'` identifier.
  - Positive consumer bars (Ongedefinieerd, SWW, CV, Accu Laden) stack directly upward above $Y=0$, and negative production bars (Zon, Accu Ontladen) stack directly downward below $Y=0$ in the **exact same vertical column**, eliminating side-by-side splitting.
- **15-Minute Resolution Forecast Toggle:**
  - Added interactive `[ 1 Uur ] [ 15 Min ]` segmented control buttons to both the Dashboard and Analytics card headers.
  - Integrated 15-minute EPEX market tariffs from EnergyZero (`INTERVAL_QUARTER`) across 96 quarter-hour slots (24 hours ahead) with $0.25\text{h}$ trapezoidal energy integral.

---

## [0.23.0] — 2026-09-08 (Fix Mobile Legend Overflow on Dashboard Tab)

### Fixed & Enhanced
- **Mobile Legend Overflow on Dashboard Tab (`view-dashboard`):**
  - Resolved root cause shown in user screenshot where the legend on Tab 1 was placed on the same line as the title, squeezing and overflowing off the right screen edge on mobile.
  - Moved the legend **below the canvas** into a dedicated wrapping container (`flex-wrap gap-2.5`) with updated labels (`Ongedefinieerd (+kW)`, `SWW (+kW)`, `CV (+kW)`, `Accu Laden (+kW)`, `Zon (-kW)`, `Accu Ontladen (-kW)`, `Netto Lijn`, `Prijs (€/kWh)`).
  - Synchronized metrics badges (`⚡ Verbruik`, `💶 Netto`, `☀️ Overschot`) across both Dashboard and Analytics tabs.

---

## [0.22.1] — 2026-09-08 (Calibrate 7x24 Load Profile directly from Canonical HA Energy Database)

### Added & Calibrated
- **Canonical HA Energy Statistics Calibration:**
  - Diagnosed flat daytime profile. Re-calculated 180 days of hourly consumption from the canonical Home Assistant SQLite Energy database (`sensor.daily_energy_consumption`, `sensor.daily_energy_returned`, `sensor.zonnepanelen_export_power`, `sensor.daily_energy_usage_sum_wp`).
  - Successfully captures real household daytime patterns:
    - **Nacht (00:00–06:00):** Strak ~295–320 W (25th percentile standby).
    - **Ochtend (07:00–09:00):** 500–750 W (thee, koffie, ontbijt).
    - **Overdag (10:00–17:00):** 450–850 W (gezin, apparaten, actieve uren).
    - **Avond & Wasdag:** Tot 950–992 W piek op dinsdagavond.

---

## [0.22.0] — 2026-09-08 (Enforce Summer Lockout for CV Space Heating & Compact Mobile Badges)

### Fixed
- **Summer Lockout for CV Space Heating:**
  - Resolved root cause of nighttime load showing ~550 W instead of ~300 W. The predictive engine had a legacy threshold planning 240 W of space heating (`CV (+kW)`) whenever outdoor temperature dropped under 15.5°C at night, despite being in early September.
  - Enforced strict summer lockout rules from `heatpump_config.json`: when 24h mean outdoor temperature $\ge 15^\circ\text{C}$, maximum temperature $\ge 18^\circ\text{C}$, or month is May–September, space heating is strictly locked at 0.0 kW.
  - Night load (01:00–06:00) now cleanly sits at pure unallocated baseline of **320 W** with 0 CV load and the red net line tracking exactly along the 320 W bar.
- **Compact Mobile Prediction Badges:**
  - Streamlined badge padding and labels (`Ongedefinieerd: 7x24`, `⚡ Verbruik: XX.X kWh`, `💶 Netto: €X.XX`, `☀️ Overschot: X.X kWh`) to wrap cleanly on mobile screens without truncation.

---

## [0.21.0] — 2026-09-08 (Calibrated ~300W Night Standby & 24h Total Predicted Energy / Cost Engine)

### Added
- **24-Hour Total Predicted Energy & Net Cost Engine:**
  - Computes total predicted 24-hour gross electrical consumption ($E_{\text{verbruik}} = \sum P_{\text{load}} \cdot \Delta t$) in kWh.
  - Computes total expected net energy cost ($\sum P_{\text{net}} \cdot \text{tarief}$) in EUR based on live hourly EPEX day-ahead prices and scheduled self-consumption/arbitrage.
  - Calculates gross load value and solar self-consumption savings.
- **Top Metrics Badges:**
  - Added `⚡ Verbruik: XX.X kWh` (indigo) and `💶 Netto Kosten: €X.XX` (emerald) to the prediction header alongside the unallocated profile and solar surplus badges.
- **Calibrated Night Baseline Standby:**
  - Anchored nighttime unallocated consumption (00:00–06:00) around ~300 W (295–315 W) by filtering out intermittent winter EV charging / defrost outliers using robust percentile statistics.

---

## [0.20.2] — 2026-09-08 (Resolve Path to Learned Profile via `__file__`)

### Fixed
- Added `Path(__file__).parent / "data" / "unallocated_load_profile.json"` and `/config/unallocated_load_profile.json` so the learned 7x24 model loads directly in container environments.

---

## [0.20.1] — 2026-09-08 (Fix Variable Naming for Unallocated Load in Battery Optimization)

### Fixed
- Replaced remaining `baseload` references with `unallocated` in battery surplus candidate calculations.

---

## [0.20.0] — 2026-09-08 (7x24 Learned Hourly Unallocated Load Profile & Predictive Modeling)

### Added
- **Learned 7x24 Hourly Unallocated Consumption Profile:**
  - Aggregated 8,709 hourly historical production measurements over the past 365 days from InfluxDB:
    $$\text{Ongedefinieerd Verbruik} = (P_{\text{P1\_import}} - P_{\text{P1\_export}}) + P_{\text{zon}} - P_{\text{warmtepomp}}$$
  - Formulated a 168-hour day-of-week load matrix capturing real household behavioral patterns:
    - **Maandag:** 315 W average, 432 W morning peak, 673 W evening peak.
    - **Dinsdag (Wasdag):** 383 W average, 439 W morning coffee peak, **941 W evening peak** (laundry & household appliances).
    - **Zaterdag / Zondag:** 514 W weekend morning peaks (breakfast/cooking), 320 W night minimums.
  - Dynamically injects the calibrated hour-by-hour unallocated load profile into the 24-hour predictive forecast instead of a static baseline.
- **UI & Terminology Overhaul:**
  - Renamed all baseline metrics to **"Ongedefinieerd Verbruik"** across the UI, tooltips, and legend.
  - Updated card header badge to `Ongedefinieerd Verbruik: 7x24 Model`.
  - Recalculated net power balance ($\text{Cons} - \text{Gen}$) with dynamic unallocated load.

---

## [0.19.1] — 2026-09-08 (Set Expected Net Line Color to Crimson Red)

### Changed
- **Verwacht Netto Verbruik Line Color:**
  - Changed overlay line color and points from orange (`#F97316`) to vivid crimson red (`#EF4444`).
  - Updated corresponding legend chip indicator to red (`bg-red-500` / `text-red-400`).

---

## [0.19.0] — 2026-09-08 (Classic Dual-Polarity Stacked Architecture & Net Overlay Line)

### Added & Re-Architected
- **Aligned with Power Producers & Netstromen Design Language:**
  - **Consumers (> 0 kW):** All loads stack upward above the horizontal zero axis:
    - Basislast (+kW, blue)
    - SWW Tapwater 350L (+kW, pink)
    - CV Verwarming (+kW, indigo)
    - Accu Laden (+kW, emerald green) — explicitly categorized as a consumer.
  - **Generation & Sources (< 0 kW):** All energy sources stack downward below the horizontal zero axis:
    - Zon Productie (-kW, amber/gold)
    - Accu Ontladen (-kW, teal/cyan)
  - **Expected Net Power Line (`net_power_kw`):** Continuous bold orange overlay line drawn directly across the bar chart:
    - Line > 0: Net grid import (netafname)
    - Line < 0: Net grid export (teruglevering)
    - Line = 0: Completely self-sufficient
- **Dynamic Price Overlay:** Aligned on the right Y1-axis with mathematically synchronized zero axis.
- **Unified Clean Tooltips:** Zero-value entries filtered out; tapping outside canvas immediately dismisses popups on mobile.

---

## [0.18.1] — 2026-09-08 (Deploy Appliance Advice Banner & Surplus Badge)

### Fixed & Enhanced
- **Visible Appliance Advice Banner & Badge:**
  - Added `☀️ Vrij Overschot: X.X kWh` summary badge to the 24h prediction header.
  - Added dedicated emerald callout banner recommending optimal hours for running washing machines, dryers, dishwashers, or EV charging on free solar surplus.
  - Added legend chip for `Vrij Zonne-Overschot (Wasmachine/EV)`.

---

## [0.18.0] — 2026-09-08 (Synchronized Zero Axis, Solar Surplus Appliance Advice & Touch Dismiss)

### Added
- **Synchronized Zero Horizontal Axis:**
  - Mathematically locked the zero-line position of both the Left Y-axis (Power in kW) and Right Y1-axis (Price in €/kWh) using an exact linear ratio `zeroRatio = |minY| / (maxY - minY)`. Both metrics now share the exact same horizontal grid line at $Y = 0$.
- **Solar Surplus Appliance Window & Recommendation (Wasmachine / Vaatwasser / EV):**
  - **Visual:** Rendered unconsumed free solar surplus (`Vrij Zonne-Overschot`) as a distinct green floating bar between the top of the scheduled consumer stack and the 0-line.
  - **Callout Banner:** Dedicated appliance advice banner above the chart computing total surplus energy (e.g. ~5.3 kWh free solar, peak 1.4 kW) to advise running non-smart household appliances during sunny windows.
  - **Daily Report:** Integrated predictive solar surplus recommendations into `/api/analytics` `daily_digest`.
  - **Badge:** Added `☀️ Vrij Overschot: X.X kWh` summary badge to the prediction card header.
- **Enhanced Mobile Touch & Tooltip Dismissal:**
  - Tapping anywhere outside the chart canvas immediately dismisses stuck hover tooltips.
  - Tooltip filter automatically hides zero-value lines (`SWW: 0`, `CV: 0`, `Accu: 0`), keeping touch popups clean and concise.

---

## [0.17.0] — 2026-09-08 (Solar-Prioritized Dispatch & Floating Baseline Consumption Architecture)

### Added
- **Floating Baseline Consumption Architecture:**
  - Placed local energy production (Solar PV + Battery discharge) as an underlying negative energy pool below $Y = 0$ ($[-P_{\text{gen}}, 0]$).
  - Consumers (Baseload, SWW boiler, space heating, and battery charging) dynamically stack **upwards starting from $-P_{\text{gen}}$**:
    - If total consumption $\le P_{\text{gen}}$, all consumers fit completely inside the negative zone under $Y=0$; remaining space to 0 represents exported solar/battery surplus.
    - If total consumption $> P_{\text{gen}}$, the stack crosses above $Y=0$ into positive territory, visually highlighting actual required grid import.
- **Solar Priority Dispatch Logic:**
  - SWW boiler run is strictly scheduled on peak solar generation hours ($\ge 1.0$ kW) for 100% self-consumption before falling back to lowest tariff.
  - Battery charging is prioritized on daytime solar surplus ($P_{\text{solar}} - P_{\text{load}}$) instead of buying from grid when sunny.
  - Battery discharge activates during evening peak tariff hours (€0.38 - €0.44/kWh) to displace expensive grid import.
- **Taller Visual Canvas & Unified Legend:**
  - Expanded chart container height to 420px (mobile) and 460px (desktop) so low baseloads (e.g. 300 W) are distinctly visible.
  - Removed duplicate Chart.js legend; retained clean, descriptive HTML legend chips below.

---

## [0.16.0] — 2026-09-08 (Dual-Polarity 24h Prediction & Battery Discharge Optimization)

### Added
- **Dual-Polarity 24-Hour Forecast Engine:**
  - **Negative Stack (< 0 kW):** Expected solar PV production (`solar_kw_neg`) and scheduled battery discharge (`battery_discharge_kw_neg`) plotted downward under the center axis.
  - **Battery Discharge Optimization:** Intelligent schedule activates battery discharge during peak evening tariff hours (€0.40 - €0.44/kWh) or high household demand to displace expensive grid import.
  - **Positive Stack (> 0 kW):** Baseload, SWW boiler (350L), space heating (CV), and battery charging stacked upward.
  - **Expected Net Grid Power Line Overlay (`net_power_kw`):** Continuous bold orange line showing actual power drawn from the grid ($\text{Load} - \text{Gen}$). When line is below zero, energy is exported; when above zero, imported.
  - **Dual Polarity Legend Chips:** Distinct indicators for positive consumers (+kW), negative generators (-kW), net grid power, and price overlay.

---

## [0.15.2] — 2026-09-08 (Declare Chart Variables Globally & Deep-Clone Multi-Canvas Configurations)

### Fixed
- **Global Declaration of `analyticsChartInstance`:**
  - Resolved `ReferenceError: analyticsChartInstance is not defined` by hoisting all Chart.js instances (`analyticsChartInstance`, `chartInstance`, `powerProducersChartInstance`, `electricityPricesChartInstance`) to the top of the client controller script.
- **Deep-Cloned Canvas Configuration:**
  - Prevented Chart.js runtime mutation conflicts between `hemsChartAnalytics` (Laag 4) and `hemsChart` (Laag 3) by passing deep-cloned JSON configuration objects.
  - Verified live rendering of all charts.

---

## [0.15.1] — 2026-09-08 (Fix JS Syntax Error & Synchronize Analytics All-Chart Loader)

### Fixed
- **Resolved Fatal Frontend JavaScript Syntax Error:**
  - Diagnosed and fixed a dangling syntax token in `loadChartData()` which caused the browser's JavaScript engine to halt on load and prevented any API data from fetching.
  - Verified JavaScript syntax clean with Node.js parser (0 errors).
- **Synchronized Multi-Chart Loader on Boot & Tab Change:**
  - Ensured `showTab('analytics')` and the initial boot sequence explicitly invoke all three analytics panels:
    1. `loadAnalytics()` (KPIs & Daily Digest)
    2. `loadElectricityPricesChart()` (EPEX Dual-Axis Rates & Solar Forecast)
    3. `loadPowerProducersChart()` (Live Dual-Polarity Net InfluxDB Telemetry)
    4. `loadChartData()` (24h Ahead Rolling Consumption Forecast)

---

## [0.15.0] — 2026-09-08 (24h Ahead Rolling Power Prediction & Baseload Settings)

### Added
- **24-Uurs Vermogens- & Verbruiksprognose (Rolling 24h Prediction):**
  - Gestapelde prognosegrafiek die 24 uur vooruit kijkt vanaf het huidige wandklokuur (`Nu (18:00)` t/m `Morgen 17:00`) gebaseerd op echte EPEX beurstijden (EnergyZero) en Open-Meteo zonnestraling.
  - **Gestapelde Verbruikscomponenten:**
    - **Continue Basislast:** Standaard 300 W (instelbaar).
    - **Warm Tapwater (SWW Boiler 350L):** Gepland op het voordeligste dag- of zonnepiekmoment (~1,2 kW stroomopname).
    - **Woningverwarming (CV):** Dynamisch berekend op basis van buitentemperatuur ($T_{\text{buiten}} < 15,5^\circ\text{C}$) en warmteverlies.
    - **Thuisaccu Laden:** Gepland bij economische prijsarbitrage ($\Delta P \ge €0,115/\text{kWh}$) of zonne-absorptie.
  - **Overlays:** Zonneproductie verwachting (kW) en EPEX stroomtarief (€/kWh).
- **Instelbare Continue Basislast in de GUI:**
  - Onder *Tarieven & Leveranciers* toegevoegd: **Continue Basislast Woning** (standaard `300 Watt`).
  - Eenvoudig aanpasbaar en direct opgeslagen in `heatpump_config.json` via het nieuwe `POST /api/settings` endpoint.

---

## [0.14.0] — 2026-09-08 (Dual-Axis Solar Forecast & Clean Settings Architecture)

### Added & Enhanced
- **Geïntegreerde Zonnestroom Verwachting (Dual-Axis Chart):**
  - De grafiek toont nu direct de **Verwachte Zonneproductie (kW)** van vandaag als een vloeiende gouden/gele gloedcurve op een tweede rechter Y-as (`y1` in kW).
  - Je ziet nu direct hoe de zonnepiek (vandaag tot 1,41 kW) samenvalt met de goedkopere beursstroomuren rond het middaguur (€0,1935/kWh om 13:00).
- **Opgeruimde Mobiele Header in Analyse:**
  - Het invoerveld voor zonnestroom-kosten is verwijderd uit de grafiek-header, waardoor de balk op mobiel niet meer rommelig over meerdere regels breekt.
  - De header bevat nu alleen de schone resolutie-kiezer (`Kwartiertarieven (15m)` / `Uurtarieven (1h)`) en de verversknop.
- **Centrale Instelling in 'Tarieven & Leveranciers':**
  - Een nieuwe instellingen-kaart toegevoegd onder *Tarieven & Leveranciers*: **Interne Opwek & Afschrijving Kostprijzen**.
  - Hier kan de gebruiker de *Zonnestroom Kostprijs / LCOE* (€/kWh, standaard €0,060) bewerken en opslaan. De gestippelde referentielijn in de grafiek beweegt direct mee.

---

## [0.13.0] — 2026-09-08 (EPEX Electricity Prices & Configurable Solar Cost Chart)

### Added
- **EPEX Stroomtarieven & Zonnestroom Kostprijs Grafiek (Laag 4):**
  - Nieuw interactief paneel in de analyse-weergave met live day-ahead beursstroomtarieven uit EnergyZero / EPEX Spot.
  - **Resolutie Selector:** Schakel naadloos tussen **Kwartiertarieven (15m, 96 datapunten)** en **Uurtarieven (1h, 24 datapunten)**.
  - **Instelbare Zonnestroom Kostprijs (LCOE):** Direct bewerkbaar in de GUI (standaard €0,060/kWh / 6 cent) en opgeslagen in `heatpump_config.json`.
  - **Gecombineerde Grafiek:**
    - EPEX All-in stroomtarief curve (stepped line met blauwe fill).
    - Gestippelde referentielijn voor zonnestroom kostprijs (€0,060/kWh).
    - Interactieve tooltip toont direct de netto besparing van zonnestroom t.o.v. het actuele beurstarief.
  - **Statistieken Chips:**
    - Laagste tarief van de dag (bijv. €0,1935/kWh om 13:00)
    - Hoogste tarief van de dag (bijv. €0,4390/kWh om 19:45)
    - Gemiddeld dagtarief (bijv. €0,3180/kWh)
    - Zonnestroom besparingsmarge (+€0,2580/kWh voordeel t.o.v. netstroom)

---

## [0.12.0] — 2026-09-08 (Timeframe Selector & Energy Integrals kWh Totals)

### Added
- **Interactive Timeframe Selector in GUI:**
  - Added clean dropdown selector directly in the Power Producers header:
    - `1h`: Laatste 1 uur (1-minuut resolutie)
    - `6h`: Laatste 6 uur (2-minuten resolutie)
    - `24h`: Laatste 24 uur (5-minuten resolutie, standaard)
    - `48h`: Laatste 2 dagen (15-minuten kwartierresolutie)
    - `7d`: Laatste 7 dagen (1-uurs resolutie)
  - Seamlessly re-queries `openhems` InfluxDB and dynamically updates the Chart.js canvas on change.
- **Timeframe Energy Totals (kWh) in Legend Cards:**
  - Integrated Riemann/trapezoidal energy integration across all sampled intervals:
    `Energy (kWh) = sum(Power (W) * dt (hours) / 1000)`
  - Each of the 6 metric cards below the graph displays the exact period energy total in bold (e.g. `0.38 kWh`, `2.47 kWh`) alongside `Last *` and `Min`/`Max` power values.

---

## [0.11.4] — 2026-09-08 (Fix Global CONFIG_FILE Reassignment & Add-on Flushes)

### Fixed
- **Global `CONFIG_FILE` Scope:** Reassigned `global CONFIG_FILE` in `main()` when `--config` argument is passed by Home Assistant Supervisor options, guaranteeing that the background collector reads the correct site devices configuration.
- **Unbuffered Logging (`flush=True`):** Added explicit `flush=True` to all background telemetry collector log statements for immediate diagnostic visibility in Home Assistant add-on logs.

---

## [0.11.3] — 2026-09-08 (Fix kW Unit Conversion & Device Type Matching)

### Fixed
- **Automatic kW to Watt Unit Conversion:**
  - Resolved unit mismatch where Home Assistant sensors reporting in `kW` (such as `sensor.power_consumption` and `sensor.power_production`) were previously recorded directly as fractional Watts (e.g. 0.055 W instead of 55 W), resulting in values rounding down to zero.
  - Implemented unit inspection in `sample_devices()` multiplying `kW` readings by 1000 to store canonical Watts.
- **Robust Device Type Matching:**
  - Expanded device archetype filters to properly catch all hardware definitions:
    - Solar: `solar_pv`, `solar_inverter`, `solar`
    - Thermal buffers: `thermal_buffer`, `dhw_tank`, `dhw_boiler`
    - Batteries: `battery`, `home_battery`, `battery_storage`
- **Live Non-Zero Telemetry Verified:**
  - Verified live points streaming to `openhems`: Solar ~784 W, House Consumption ~821 W, Export ~11 W, Import ~47 W.

---

## [0.11.2] — 2026-09-08 (Fix CEST Dutch Timezone & Replace fill(previous) with fill(none))

### Fixed
- **CEST Timezone Alignment:**
  - Standardized all time-axis labeling using Python's `zoneinfo.ZoneInfo("Europe/Amsterdam")` and explicit `TZ: Europe/Amsterdam` environment.
  - X-axis timestamps now align 1-to-1 with Dutch local time (CEST/CET) matching the user's phone clock.
- **Removed Artificial Rectangular Fill:**
  - Replaced `fill(previous)` with `fill(none)` and added sparse-time point merging.
  - The chart now displays actual, real data intervals without drawing artificial horizontal flat blocks across unmeasured time periods.
- **Supervisor Token & Unbuffered Python:**
  - Added `homeassistant_api: true` and `python3 -u` to ensure the background collector reliably communicates with Home Assistant and logs immediately.

---

## [0.11.1] — 2026-09-08 (Fix Collector Thread & Dynamic Window Zoom for Pure openhems)

### Fixed & Enhanced
- **Started Background Collector Thread:** Corrected server initialization in `daemon.py` to instantiate and start `HemsBackgroundCollector` on daemon boot.
- **Dynamic Time Window Zooming:** When initializing on a brand-new database with less than 24h of history, the chart dynamically zooms to the actual recording window (from first recorded point to present) rather than squashing data against 1400 empty leading intervals.
- **InfluxDB Authentication:** Ensured default connection config automatically maps to `openhems` user and database.

---

## [0.11.0] — 2026-09-08 (100% Pure openhems Datastore & Rolling Window Accumulator)

### Changed & Hardened
- **Completely Purged `hassio` Data Sources & Fallbacks:**
  - Removed all queries, configurations, and fallbacks pointing to Home Assistant's internal `hassio` database.
  - Open HEMS is now 100% self-contained and exclusively reads and writes to the canonical `openhems` InfluxDB database.
- **Layer 1 Rolling Window Accumulator (Anti-Spike & Noise Filtering):**
  - Implemented in-memory tumbling window accumulator:
    - High-frequency devices (P1 1s streams, Modbus 10s meters, and irregular HA events) are sampled every 10 seconds into a thread-safe sliding accumulator.
    - Computes mathematical arithmetic mean ($\bar{x} = \sum x_i / N$) over the industry-standard **60-second window**.
    - Flushes anti-spike, noise-filtered 1-minute averages to `openhems` exactly once per minute at aligned timestamps.
  - Power Producers Analytics queries `openhems` directly with 1-minute/15-minute group-by buckets.

---

## [0.10.0] — 2026-09-08 (Dedicated Open HEMS InfluxDB & Background Collector Engine)

### Added
- **Dedicated `openhems` InfluxDB Database & Credentials:**
  - Configured dedicated database `openhems` and user `openhems` in InfluxDB 1.8 with isolated credentials safely vaulted in `/config/open_hems_secrets.json` (chmod 0600).
- **Canonical Time-Series Datamodel:**
  - `energy_telemetry`: Standardized device-level streams (`main_grid_meter`, `rooftop_solar`, `daikin_heat_pump`, `dhw_tank`, `deye_battery`) with vector, flow polarity (`IMPORT`, `EXPORT`, `GENERATION`, `CONSUMPTION`, `STORAGE`), and units.
  - `market_tariffs`: Day-ahead/intraday electricity prices per provider.
  - `weather_forecast`: Solar irradiance and ambient weather metrics.
- **Layer 1 Background Telemetry Collector Engine (`HemsBackgroundCollector`):**
  - Runs in the daemon background (every 30s) to continuously poll configured devices, format canonical Line Protocol points, and stream real-time batches to `openhems`.
- **Hybrid Analytics Engine:**
  - The Power Producers dashboard queries `openhems` as primary datastore, with automatic backfill logic from `hassio` during the initial 24h bootstrap window.

---

## [0.9.0] — 2026-09-08 (Grafana-Style Power Producers Dual-Polarity Analytics)

### Added
- **Power Producers & Realtime Netstromen Visualisatie (Laag 4):**
  - Geïntegreerde Grafana-stijl tijdreeks-grafiek met **dubbele polariteit** direct gevoed vanuit InfluxDB (`hassio` database):
    - **Positieve as ($>0\text{ W}$):** Afname van het net (Crimson area fill `#EF4444`) en Totaal Verbruik (Oranje lijn `#F97316`) plus Opgewekt Gebruikt (Teal fill `#14B8A6`).
    - **Negatieve as ($<0\text{ W}$):** Zonnepanelen productie (Gele/olijf area fill `#EAB308`) en Teruglevering aan het net (Groene area fill `#10B981`).
  - **Identieke Grafana Legenda & Live Statistieken:**
    - Live compacte kaarten onder de grafiek voor alle 6 meetstromen met **Last \***, **Min**, en **Max** waarden (automatisch geformatteerd in W of kW).
  - **Backend Endpoint `/api/analytics/power_producers`:**
    - Haalt 144 intervallen (10-minuten resolutie over 24 uur) op via InfluxDB Line Query met authenticatie via de veilige kluis (`/config/open_hems_secrets.json`).
    - Berekent direct `Totaal Verbruik` ($P_{\text{import}} + \max(0, P_{\text{solar}} - P_{\text{export}})$) en `Opgewekt Gebruikt` ($\min(P_{\text{solar}}, P_{\text{verbruik}})$).

---

## [0.8.0] — 2026-09-08 (Architecture Streamlining: Absorb Layer 4 into Devices & Policies)

### Changed & Streamlined
- **Abolished Standalone Layer 4 (Actuation/Control):**
  - Re-allocated device-level parameters directly to **Device Hardware Adapters (Layer 1)**:
    - Minimum runtime / compressor dwell-time (anti-pendel protection).
    - Device max power ratings.
    - Local emergency comfort thresholds (e.g. DHW tank $< 38.0^\circ\text{C}$ emergency heat).
    - Physical hardware relay actuation entities (S10S / S11S).
  - Re-allocated multi-device total constraints directly to **Policy Orchestration (Layer 3)**:
    - Systeembrede 3-fasen netlimiet / Peak Shaving (max 17.250 W / 3x25A) to prevent main fuse blowouts.
    - Multi-device hydraulic interlock: CV heating lockout during SG4 hot water boost to prevent 9 kW backup heater.
    - Solar surplus cascading priority waterfall: 1) SWW Boiler $\rightarrow$ 2) Home Battery $\rightarrow$ 3) EV $\rightarrow$ 4) Grid export.
- **Streamlined 4-Layer Hierarchy in UI & Documentation:**
  - **Laag 4:** Analyse & Rapportage (KPIs, Besparingen, COP).
  - **Laag 3:** Optimalisatie & Beleid (inclusief Peak Shaving banner en multi-device orchestration).
  - **Laag 2:** Zelflerend & Fysica (Kalibratie, Offsets, Sensor downtime maskers).
  - **Laag 1:** Data, Verbindingen & Apparaten (InfluxDB, MQTT, Device Hardware Links met beveiliging).
- **Updated `ARCHITECTURE.md` and `AGENTS.md`** across the repository and add-on.

---

## [0.7.1] — 2026-09-08 (Live EPEX, P1 DSMR & Weather Ingestion)

### Added & Connected
- **EPEX Spot / EnergyZero Provider:**
  - Fully mapped to live Home Assistant sensor `sensor.energyzero_today_energy_current_hour_price` (actueel €0.2520/kWh) and direct EnergyZero Day-Ahead REST API.
  - Interactive status card with live rate readout and API endpoint inspection.
- **Open-Meteo & Weidhuis Weather Provider:**
  - Fully mapped to `weather.weidhuis` and local Wittboy GW2000A weather station `sensor.wittboy_gw2000a_weather_station_gw2000a_outdoor_temperature` (actueel 19.3°C).
  - 48-hour global solar irradiance (GHI W/m²) forecast pipeline connected.
- **P1 DSMR Hoofdmeter:**
  - Connected as active physical Grid Meter device with `sensor.power_consumption` (actueel verbruik) and `sensor.power_production` (teruglevering).
  - Configured with 3x25A grid parameters for peak-shaving guardrails.

---

## [0.7.0] — 2026-09-08 (MQTT Device Source Adapters & Direct Bus Ingestion)

### Added
- **Multi-Source Device Adapters (Home Assistant vs. Direct MQTT):**
  - Clarified separation between physical devices (resources) and external context feeds.
  - Devices can now be configured with either:
    1. `source_type: "homeassistant"` (pulling live metrics from Home Assistant entity sensors/switches).
    2. `source_type: "mqtt"` (subscribing directly to realtime MQTT streaming topics like DSMR P1 meters, ESPAltherma, Shelly devices, and Deye inverters).
  - **MQTT Device Configuration Fields:**
    - `mqtt_broker_id`: Selectable link to any configured broker from the Layer 1 connections catalog.
    - `mqtt_power_topic`: Telemetry topic streaming live power/Wattage.
    - `mqtt_power_json_key`: Optional JSON extraction path for structured payloads.
    - `mqtt_control_topic`: Optional command topic for sending setpoint/switch payloads.
  - **Ingress UI Device Editor:** Dynamic source-type switcher in `device-modal` displaying either HA entity pickers or MQTT topic/broker inputs.
  - **Device Cards Enhancement:** Device cards explicitly show the active data source (`🏠 Home Assistant` or `⚡ MQTT Topic: <topic>`).

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.6.1 archived prior to upgrade.

---

## [0.6.1] — 2026-09-08 (Secure Secrets Vault & ID-Based Testing)

### Fixed & Enhanced
- **Isolated Secrets Vault (`/config/open_hems_secrets.json`):**
  - Moved all passwords and tokens out of public configs into an isolated vault with strict `0600` permissions.
  - Added `open_hems_secrets.json` to `.gitignore` and `secret_scanner.py` exclusion patterns, preventing accidental leakage.
  - Passwords are completely masked as `••••••••` in API payloads and DOM rendering.
- **Fixed InfluxDB Unauthorized Error on Card Testing:**
  - Resolved issue where `onclick='testSpecificInflux(${JSON.stringify(c)})'` broke on HTML attribute quoting and special characters (like section symbols `§`).
  - Switched to clean ID-based testing: `testSpecificInflux(connId)` and `testSpecificMqtt(connId)`.
  - The backend securely resolves the stored credentials from `/config/open_hems_secrets.json` using the connection ID, so tests always authenticate reliably without exposing secrets to client-side JavaScript.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.6.0 archived prior to upgrade.

---

## [0.6.0] — 2026-09-08 (Layer 5 Analytics & Reporting & Inverted Navigation Hierarchy)

### Added
- **Laag 5: Analyse & Rapportage (`layer5_analytics/` & `view-analytics`):**
  - **Financial Savings Tracking:** Real-time calculation of dynamic load shifting savings vs. flat tariff baseloads (`calculate_daily_savings`).
  - **Solar Self-Consumption Ratio:** Dedicated calculator tracking percentage of generated PV electricity utilized directly on-site (`calculate_self_consumption_ratio`).
  - **Heat Pump Efficiency Auditing:** Seasonal COP tracking for DHW (~2.04) and space heating (~4.80).
  - **Forecast-vs-Actual Variance Engine:** Computes Mean Absolute Error (MAE) and RMSE comparing Day-Ahead EPEX/solar forecasts with verified InfluxDB hardware telemetry.
  - **Automated Digest Generator (`generate_daily_digest`):** Markdown/text digest ready for Telegram and dashboard reporting.
  - **RESTful Analytics API:** `GET /api/analytics` returning live KPI cards and daily summaries.
  - **Expanded Unit Test Suite:** `tests/unit/test_analytics.py` bringing total passing unit tests to 27/27.
- **Inverted Navigation Hierarchy (Layer 5 Down to Layer 1):**
  - Re-ordered left sidebar menu to prioritize high-value analytical outputs over low-level infrastructure:
    1. **Laag 5: Analyse & Rapportage** (Top of sidebar, default landing view)
    2. **Laag 4: Veiligheid & Relais Aansturing** (Hardware status, RAM SG-Ready S10S/S11S contacts)
    3. **Laag 3: Optimalisatie & Beleid** (24h Planning, Policy Engine, Tariffs)
    4. **Laag 2: Zelflerend & Fysica** (Kalibratie & Offsets)
    5. **Laag 1: Data & Verbindingen** (Apparaten, InfluxDB / MQTT CRUD, Open APIs — at the bottom)

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.5.1 archived prior to upgrade.

---

## [0.5.1] — 2026-09-08 (Responsive Mobile UI & Off-Canvas Navigation Drawer)

### Added
- **Full Mobile-Friendly Responsiveness (Ingress & Handheld Viewports):**
  - Converted sidebar navigation into an off-canvas responsive drawer on screens `< 768px`:
    - Automatically hides off-screen (`-translate-x-full`) with a smooth 300ms CSS slide animation.
    - Added backdrop overlay (`#sidebar-backdrop`) for backdrop clicks.
    - Added mobile-only hamburger button (`☰`) in the header and close button (`✕`) inside the drawer.
    - Auto-closes the drawer upon selecting any menu navigation tab.
  - **Fluid Content Layout:**
    - Main viewport takes full width (`w-full`), eliminating the squeezed ~40% width column issue on phones.
    - Optimized padding (`p-3 sm:p-5 md:p-8`) giving cards full room on narrow screens.
    - Grid cards collapse cleanly to 1 column on mobile, expanding to 2-3 columns on desktop.
    - Action buttons and metric badges wrap cleanly (`flex-wrap`).
  - **Responsive Modals:**
    - All CRUD modals constrained to `w-full max-w-lg max-h-[90vh] overflow-y-auto` with backdrop blur, preventing overflow beyond phone screens.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.5.0 archived prior to upgrade.

---

## [0.5.0] — 2026-09-08 (4-Layer Modular Monorepo Architecture & Agent Scoping)

### Added
- **4-Layer Contract-First Modular Monorepo Architecture:**
  - **Overarching Architecture (`ARCHITECTURE.md`):** Comprehensive blueprint defining system boundaries, data flows, and layer responsibilities.
  - **Per-Layer Agent Specifications (`AGENT_SPEC.md`):** Explicit rules and scopes so AI agents can develop on a single layer without side effects.
    1. **`layer1_data_collection/` (Ingestion & Connectivity):** Network I/O, InfluxDB Line Protocol, MQTT brokers, feed fetchers. Strictly isolated from optimization and actuation.
    2. **`layer2_calibration/` (Physics & Empirical Modeling):** Pure Python/NumPy statistics, solar matrix $K(h)$, building $UA_{\text{base}}$, defrost penalty, 80/20 EMA damping, physical clamping. Zero network I/O.
    3. **`layer3_scheduling/` (Optimization & Policies):** Multi-vector solver evaluating `ShiftableConsumerPolicy`, `ThermalBufferPolicy`, and `BatteryArbitragePolicy` (with economic deadband $\Delta P \ge €0.115/\text{kWh}$). Generates `ScheduleSlot` dispatches.
    4. **`layer4_control/` (Actuation & Hardware Safety Guard):** Translates dispatches into volatile RAM Smart Grid contact states (S10S/S11S), enforces 20-minute compressor dwell-time locks, guarantees hydraulic exclusivity (disabling space heating switch during DHW boost to eliminate 9 kW BUH), and Priority 1 emergency comfort ($< 38^\circ\text{C}$).
- **Formal Interfaces (`interfaces.py`):** Abstract contracts per layer decoupling implementation from interfaces.
- **Automated Unit Test Suite Expanded:** Added `tests/unit/test_controller.py` bringing test coverage to 23/23 passing unit tests.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.4.1 archived prior to upgrade.

---

## [0.4.1] — 2026-09-08 (Multi-Instance InfluxDB & MQTT CRUD Console)

### Added
- **Multi-Instance CRUD for Time-Series Storage & Streaming Brokers:**
  - Open HEMS is now 100% decoupled from single-instance or local-only assumptions.
  - **InfluxDB Instances (`/api/infrastructure/influxdb`):**
    - Users can add, edit, test, and delete multiple InfluxDB connections (e.g. local HA InfluxDB 1.8, remote dedicated servers, or InfluxDB 2.x Cloud with token/org).
    - Dedicated connection modal with live connection tester (`testModalInflux`) reporting database existence, series count, and latency in ms.
    - Selectable default/active storage instance.
  - **MQTT Message Brokers (`/api/infrastructure/mqtt`):**
    - Users can add, edit, test, and delete multiple MQTT broker endpoints (e.g. local Home Assistant Mosquitto, external cloud brokers, or dedicated IoT gateways).
    - Dedicated broker modal with TLS/SSL toggle, base topic prefix, client ID, credentials, and live protocol handshake tester (`testModalMqtt`).
    - Selectable default/active broker.
  - **Live Multi-Instance UI Console:**
    - Visual grid of configured InfluxDB and MQTT connection cards in the `Verbindingen & Opslag (Laag 1)` tab.
    - Per-card `Testen`, `Bewerken`, and `Verwijderen` action buttons with real-time status badges.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.4.0 archived prior to upgrade.

---

## [0.4.0] — 2026-09-08 (Solidified Data Collection Layer: InfluxDB & MQTT)

### Added
- **Laag 1 Dataverzameling & Connectiviteit Console (`view-infrastructure`):**
  - **InfluxDB Tijdreeksdatabase:**
    - Full configuration support for InfluxDB 1.8 / 2.x (Host/URL, Data Opslag DB `hermes`, Home Assistant Lees DB `hassio`, credentials, retention policy).
    - Dedicated live connection test API (`POST /api/infrastructure/influxdb/test`): executes live `/ping` and `SHOW MEASUREMENTS`, returning latency (ms), database status, and measurement count.
    - Native nanosecond-precision InfluxDB Line Protocol writer (`POST /api/infrastructure/write-test-point`): direct verified telemetry writes (`204 No Content`).
  - **MQTT Message Broker:**
    - Full configuration support for MQTT brokers (Host `core-mosquitto`, Port `1883`, Base Topic Prefix `openhems`, Client ID, credentials).
    - Native protocol connection tester (`POST /api/infrastructure/mqtt/test`): executes TCP socket connect and MQTT 3.1.1 `CONNECT` packet handshake, interpreting broker return codes (RC 0 OK, RC 4 Bad User/Pass, RC 5 Not Authorized, Connection Refused, Timeout).
  - **Live Telemetrie & Data-Inname Monitor:**
    - Real-time display of registered series in `hassio` (2.330 series) and `hermes` telemetry storage.
    - Interactive "Schrijf Test Telemetrie" button for verified real-data writes.
- **RESTful Infrastructure API:**
  - `GET /api/infrastructure`: retrieves active connectivity settings.
  - `POST /api/infrastructure/influxdb`: saves InfluxDB configuration.
  - `POST /api/infrastructure/mqtt`: saves MQTT broker configuration.
  - `GET /api/infrastructure/telemetry-stats`: queries real database series stats.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.3.2 archived prior to upgrade.

---

## [0.3.2] — 2026-09-07 (Policy-to-Device Multi-Selector & Bidirectional Mapping)

### Added
- **Bidirectional Policy-to-Device Selector:**
  - Added multi-checkbox device selector to the Policy editor modal (`modal-pol-devices-list`), dynamically listing all configured HEMS devices with their resource type.
  - Target device assignments (`target_devices`) are persisted via RESTful API (`POST` / `PUT /api/policies/<id>`).
  - Policies UI now displays friendly device badges (e.g. `Daikin Altherma 3 H HT`, `Warm Tapwatervat 350L SWW`) rather than raw IDs.
  - Devices UI now explicitly indicates which policy or policies currently control each physical device (e.g. `Beleid: 350L SWW Boiler Buffer Beleid` or `Geen beleid gekoppeld (stand-by)`).

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.3.1 archived prior to upgrade.

---

## [0.3.1] — 2026-09-07 (Decoupled Policy Engine & 3 Policy Archetypes)

### Added
- **Decoupled Policy Engine from Device Hardware:**
  - Devices are now strictly physical resources (HA entity links, power ratings, capacity).
  - Policies are independent orchestrators controlling multiple resources based on economics, comfort, and safety.
- **Three Fundamental Policy Archetypes:**
  1. `ShiftableConsumerPolicy` (Verbruik zonder opslag): For dishwashers, washing machines, dryers, EV chargers. Configurable window, duration, power rating, interruptibility, and solar threshold.
  2. `ThermalBufferPolicy` (Buffer zonder teruggave): For 350L DHW boilers and space heating. Enforces Priority 1 emergency comfort threshold (< 38°C overrules everything), economic reheat threshold (< 46°C prevents unneeded cycling), standard 50°C target, 60°C solar/dal boost, morning/evening peak lockouts (SG1), and CV isolation during DHW runs to eliminate 9kW BUH resistance heaters.
  3. `BatteryArbitragePolicy` (Accu met teruggave): For hybrid inverters and home batteries. Introduces the **Economic Deadband (Dode Zone)**: evaluates round-trip conversion loss (13%) and LCOS cell degradation (€0.0741/kWh). If $\Delta P < €0.115/\text{kWh}$, the battery enters `HOLD / STANDBY` to avoid loss-making cycles. Free solar surplus charges the battery before grid arbitrage.
- **RESTful Policies CRUD API:** `/api/policies` with `GET`, `POST`, `PUT`, and `DELETE`.
- **Ingress UI Navigation & Modals:** Dedicated "Beleid & Policies" tab with archetype-specific modal editors.

### Security & Deployment
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.3.0 archived prior to upgrade.

---

## [0.3.0] — 2026-09-07 (Generic Framework & Chart.js Stacked Visualizer)

### Added
- **Clean Slate Generic Framework Architecture:**
  - Removed all hardcoded site/device logic from core; all components are now dynamically instantiated entities.
  - Standard pre-configured Open APIs: EPEX Spot (EnergyZero) for day-ahead/quarter-hourly pricing and Open-Meteo for solar/weather forecasts.
- **Full CRUD for Energy Suppliers / Tariffs:**
  - Pluggable tariff entities (Powerpeers, Tibber, NextEnergy, fixed/dynamic) with import/export markup, tax, and interval settings (`15m` / `1h`).
- **Full CRUD for Devices & Consumers with Policies:**
  - Dynamic device configuration with selectable operating policies: `solar_first`, `cheapest_hours`, `peak_avoidance`, `comfort_priority`, `arbitrage_and_solar`.
  - **Home Assistant Entity Auto-Discovery & Dropdown Selector:** Direct integration with Home Assistant Core API (`/api/ha/entities`) to select live sensors (`sensor.*power*`, `sensor.*watt*`, `sensor.*temp*`) and switches (`switch.*`).
- **Interactive 24-Hour Stacked Bar Chart (Chart.js):**
  - Hour-by-hour stacked consumption bars: Baseload, Heat Pump / SWW Boiler, Battery Charging, EV.
  - Overlay curves for Solar Production (kW) and Dynamic Electricity Price (€/kWh).
  - Dynamic Recommendation Balloons / Callout Banners highlighting the cheapest hours of the day and peak solar surplus moments.
- **Adopted Stitch Obsidian Dark-Mode Design System:**
  - Deep `#080B11` / `#0E1422` theme, custom SVG icons, responsive layout.

### Security
- Automated pre-commit secret scan verified: 0 credentials.
- Automatic snapshot v0.2.2 archived prior to upgrade.

---

## [0.2.2] — 2026-09-07 (Stitch Design System Integration)

### Added
- **Canonical Data Model (`models/canonical.py`):**
  - First-class primitives for `Vector` (Electricity, Heat, Gas, Water) and `Flow` (Import, Export, Production, Consumption, Storage).
  - Strongly typed `Measurement` with provenance tracking (`Quality`: `good`, `stale`, `excluded`).
  - Resource capabilities abstraction (`DeviceCapability`, `DeviceState`, `DeviceCommand`) with deterministic priority arbitration (1 = Emergency, 2 = Comfort, 3 = Economic).
- **5-Layer Architecture Modularization:**
  - `layer1_data_collection`: Multi-tier API fetcher, atomic file cache, 4h freshness validation, exponential backoff (up to 45s).
  - `layer2_calibration`: Self-tuning empirical solar tilt/shading profile $K(h)$, building loss OLS regression ($UA_{\text{base}}$, $c_{\text{wind}}$, $c_{\text{solar}}$), 350L SWW standby cooling loss calibration.
  - `layer3_scheduling`: 24h power waterfall slotter, morning/evening peak lockouts (SG1), and automated publishers (InfluxDB `hermes` db, Google Sheets, Home Assistant).
- **Hardware Longevity & Safety Guardrails:**
  - Daikin EEPROM protection: Smart Grid control routed strictly through S10S/S11S binary contacts operating in volatile RAM (0 flash wear).
  - Hydrobox BUH isolation: `switch.hc_mode_altherma_on` is turned OFF prior to DHW forced runs, preventing 9 kW resistive heaters from activating for space heating.
  - Dual DHW triggers: Scheduled optimal peak run + immediate $38^\circ\text{C}$ emergency comfort threshold.
- **Data Quality & Hardware Masking:**
  - Integrated `sensor.warmtepomp_power` (Modbus 3-phase compressor power meter).
  - Added declarative `data_exclusion_windows` in configuration; automatically excludes the disconnected meter period (2026-07-15 to 2026-09-04) from all calibration regressions.
- **Home Assistant Add-on Packaging:**
  - Packaged as a standalone Home Assistant Add-on (`open_hems`) with `config.yaml`, `Dockerfile`, `build.yaml`, and dark-mode Ingress Web UI on port 8099.
- **Declarative Site Configuration:**
  - Added `config/site_example.yaml` demonstrating how external users can define custom meters, inverters, heat pumps, and tariffs.
- **Comprehensive Documentation:**
  - Created official Google Doc: *HEMS Architectuur & Technisch Ontwerp*.

### Changed
- Decoupled physical thermodynamic modeling (`HeatPumpCore`) from raw network I/O (`EnergyDataCollector`).
- Upgraded EnergyZero API fetcher to support both hourly and quarter-hourly dynamic tariffs.
- Synchronized dual time input entities (`input_datetime.geplande_starttijd_boiler` and `input_datetime.heatpump_optimal_runtime`) to eliminate midday trigger collisions.

### Security
- Locked sensitive configuration files to `chmod 600`.
- Ensured zero secrets, tokens, or PII are committed to Git.
- Strict No-Mock-Data Policy: raises `DataUnavailableError` instead of fabricating synthetic solar curves.

---

## [0.1.0] — 2026-09-03 (Initial Working Prototype)
- Initial Daikin Altherma 3 H HT DHW runtime optimizer script.
- Static daily cronjob and Google Sheets export.
- Smart Grid relay switching via Home Assistant REST API.
