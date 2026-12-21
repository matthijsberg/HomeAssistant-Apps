# Changelog

## 0.2.1

## 🐛 Bug fixes

- 🔧 Fixed false-positive OCCT B-Rep boolean intersections in `check_swept_interference` when rotating STEP single-solid or multi-solid `Compound` assemblies around a non-origin `pivot_xy` by normalizing imported STEP shapes (`_normalize_occt_shape`) and transforming each constituent solid directly (`_transform_occt_shape`) so outer `Compound` wrappers keep an identity `TopLoc_Location`.

## 🧰 Maintenance

- 🧪 Added regression test `test_occt_step_compound_rotation_around_non_origin_pivot` covering both single-solid and multi-solid STEP `Compound` rotational sweeps around non-origin pivots (35/35 tests passing).
- 🛡️ Verified clean security diff review via Mantis Security Agent (`cad-mcp` v0.2.1 patch release) [Job: rev_6db12a9655, Verdict: CLEAN]

## 0.2.0

## What’s changed

- 🔍 Added deterministic **FDM Printability & DFM Audit** MCP tool (`audit_fdm_printability`) powered by `trimesh==5.2.5` + `shapely==2.2.0` with 10 built-in material profiles (`generic_fdm_04`, `pla`, `pla_matte`, `pla_cf`, `petg`, `petg_hf`, `tpu_68d`, `tpu_95a`, `asa`, `abs`) and optional bounded `dfm_rules.yaml` overrides (watertightness, body count, bed contact, exact all-layer `dz=0.20 mm` floating islands, cantilevered overhang angle/step-out, anchored interior bridges/ceilings, single-nozzle mitre morphological opening survival scaled by `nozzle_mm`, exact hole-wall distance, and sampled local wall thickness).
- 🔄 Added **Swept Interference & Clearance** MCP tool (`check_swept_interference`) supporting discrete sampled-pose linear (`translate`) and rotational (`rotate`) motion sweeps with exact OCCT B-Rep boolean intersections per pose for STEP assemblies (`occt_brep_sampled_poses`) and watertight containment + full edge-crossing + deterministic subdivided surface proximity with certified geometric covering radius (`max_edge / sqrt(3)`) for STL/3MF meshes (`trimesh_sampled_proximity`).
- 📏 Added **Cylindrical Bore Tolerance-Stackup** MCP tool (`check_tolerance_stackup`) evaluating tightest (MMC), nominal, and loosest (LMC) diametral fits against measured part OD and XY print tolerance.
- ✅ Added unified **Mechanical Verification Pipeline** MCP tool (`run_mechanical_verification`) orchestrating part DFM audits, sampled-pose interference sweeps, and bore stackup checks into a single `pass / warn / fail` JSON gate report with prioritized `action_items`.

## 🛡️ Security

- 🧱 Executed all v0.2.0 verification tools in bounded, allowlisted-env subprocesses (`cad_mcp_app.verify_runner`, excluding bearer & HA supervisor tokens) dispatched via a dedicated cancellation-safe `ThreadPoolExecutor(max_workers=2)` (`loop.run_in_executor`), with strict `WorkspacePathGuard.resolve_input()` path jailing, `.3mf` zip-bomb & file-size (`CAD_MCP_MAX_AUDIT_BYTES`), layer-count (`CAD_MCP_MAX_AUDIT_LAYERS`), triangle-count (`CAD_MCP_MAX_AUDIT_TRIANGLES`), batch-size, timeout, and fail-closed `RLIMIT_DATA` caps.

## 🧰 Maintenance

- 🧪 Expanded test suite to 34 unit, subprocess, and ASGI integration tests covering FDM printability (overhangs, anchored bridges vs cantilevers, interior ledges/cones, morphological fin erosion, nozzle scaling, float32 Z precision), sampled-pose interference (OCCT B-Rep, coincident/crossing meshes, certified geometric covering radius, mixed STEP+STL deflection), cylindrical bore stackup, path jailing, and cancellation-safe concurrency caps.
- 🛡️ Verified clean security diff review via Mantis Security Agent (`cad-mcp` v0.2.0 release) [Job: rev_7651e24e01, Verdict: CLEAN]

## 0.1.0

## What’s changed

- 🎉 Initial release of **CAD Headless MCP** (`slug: cad_mcp`) wrapping `build123d-mcp==0.3.93` (OpenCascade, `build123d`, `bd_warehouse`, `augura`, `specify-core`, headless VTK) over Streamable HTTP (`/mcp`) with an unauthenticated `/health` endpoint.
- 📂 Separate read/write (`workspace_root`, `allowed_roots`) and read-only (`allowed_read_roots`, default `/share/kicad`) path jailing enforced across both parent and spawned worker subprocesses, plus `path_aliases` and `cad_workspace_info` discovery tool.

## 🛡️ Security

- 🔐 Pure ASGI mandatory constant-time UTF-8 byte Bearer token authentication (`secrets.compare_digest`), atomic `0600` persistent 256-bit token provisioning (`/data/bearer_token.txt`), worker env token stripping, DNS-rebinding Host/Origin allowlisting (including dynamic Supervisor hostnames), and websocket scope rejection.
- 🛡️ Fail-closed parent + worker workspace path jailing (`sitecustomize` exits non-zero on error) covering MCP file tools, `build123d` direct C++ exporters/importers (`export_to_pcbway` disabled), and a scoped PEP 578 `sys.addaudithook` during `execute()`/`execute_file()`, with most-specific-root-wins RO/RW precedence and read-only tiebreaking.

## 🧰 Maintenance

- 🧪 Added 23 unit, subprocess, real `run.sh`, and spawned-worker integration tests (`tests/`) plus `scripts/setup.sh` and `scripts/demo.sh`.
- 🛡️ Verified clean security diff review via Mantis Security Agent (`cad-mcp` v0.1.0 hardened release) [Job: rev_bf06a9be99, Verdict: CLEAN]
