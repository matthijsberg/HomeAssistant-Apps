# CAD Headless MCP (Home Assistant App)

**Version:** `0.2.0`

A lightweight, headless **build123d (OpenCascade) Mechanical CAD & Deterministic FDM Verification Streamable HTTP MCP server** for Home Assistant OS — built on **Debian Bookworm (Python 3.12)** with zero VNC or desktop GUI overhead.

## Capabilities (v0.2.0)
- **Deterministic Mechanical & FDM Verification Gates (Isolated Subprocess):**
  - `audit_fdm_printability`: All-layer (`dz=0.20 mm` default) watertightness, body count, first-layer bed contact, floating islands, support-free overhang angle/step-out, unsupported interior ceilings/bridges, single-nozzle erosion survival, exact hole-wall distance, and sampled minimum local wall thickness across built-in material profiles (`generic_fdm_04`, `pla`, `pla_matte`, `pla_cf`, `petg`, `petg_hf`, `tpu_68d`, `tpu_95a`, `asa`, `abs`) + optional `dfm_rules.yaml` overrides.
  - `check_swept_interference`: Discrete sampled-pose linear (`translate`) and rotational (`rotate`) interference & clearance checks using exact OCCT B-Rep booleans per pose for STEP assemblies or watertight containment + full edge-crossing + deterministic subdivided surface proximity with certified mesh covering radius (`max_edge / sqrt(3)`) for STL/3MF meshes.
  - `check_tolerance_stackup`: Worst-case MMC (tightest), nominal, and LMC (loosest) cylindrical bore fit tolerance-stackup verification.
  - `run_mechanical_verification`: Unified single-call verification pipeline returning one `pass / warn / fail` JSON gate report with prioritized `action_items`.
- **Parametric B-Rep Modeling (`build123d` + OpenCascade):** Incremental modeling, boolean checks, mechanical joints, and atomic script execution (`execute`, `execute_file`).
- **Geometric Inspection Primitives:** Volumetric/mass/inertia measurement (`measure`), watertight/manifold B-Rep `validate`, static `clearance`, `align_check`, `cross_sections`, `find_holes`, `find_bosses`, `inspect_features`, `diff_step`, and `augura` printability checks.
- **Standard Parts (`bd_warehouse`):** Threads, fasteners, bearings, and gears available directly inside the sandbox.
- **Headless Visual Previews & Exports:** Offscreen VTK PNG renders (including `clip_plane` cutaways and labels), HLR SVG/DXF projections, and STEP/STL/3MF exports (`export`, plus `bank_candidate` atomic write-and-reimport STEP validity promotion).
- **KiCad Co-Design Ready:** Separates read/write CAD roots (`/share/cad`) from read-only import roots (`/share/kicad`) so enclosures and brackets can import PCB STEP models safely.
- **Fail-Closed Security:** Pure ASGI constant-time Bearer token auth (mandatory startup check, secret stripped from worker env), cross-process symlink-safe path jailing covering both MCP tools and `build123d` direct exporters/importers, `path_aliases`, `read_only` mode, worker `RLIMIT_DATA`/`RLIMIT_CPU` controls, and DNS-rebinding Host validation (including dynamic Supervisor hostnames).

## Quickstart (Home Assistant)
1. Sync or install the add-on (`slug: cad_mcp`) in Home Assistant OS.
2. Configure `workspace_root` (`/share/cad`), `allowed_roots`, `allowed_read_roots` (`/share/kicad`), and optional `path_aliases`.
3. Start the app and verify `GET http://<hostname>:8000/health` (`local-cad-mcp` for local installs, `<repo-hash>-cad-mcp` for GitHub repository installs).
4. Connect any Streamable HTTP MCP client to `http://local-cad-mcp:8000/mcp` with header `Authorization: Bearer <token>` (auto-generated in `/data/bearer_token.txt` if `bearer_token` option is left empty).

## Local Development
```bash
./scripts/setup.sh
./scripts/demo.sh
```
