# CAD Headless MCP (Home Assistant App)

**Version:** `0.1.0`

A lightweight, headless **build123d (OpenCascade) Mechanical CAD Streamable HTTP MCP server** for Home Assistant OS — built on **Debian Bookworm (Python 3.12)** with zero VNC or desktop GUI overhead.

## Capabilities (v0.1.0)
- **Parametric B-Rep Modeling (`build123d` + OpenCascade):** Incremental modeling, boolean checks, mechanical joints, and atomic script execution (`execute`, `execute_file`).
- **Geometric Inspection Primitives:** Volumetric/mass/inertia measurement (`measure`), watertight/manifold B-Rep `validate`, static `clearance`, `align_check`, `cross_sections`, `find_holes`, `find_bosses`, `inspect_features`, `diff_step`, and `augura` printability checks. *(Deterministic all-layer FDM DFM, swept kinematic, and tolerance-stackup acceptance gates are planned for v0.2.0.)*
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
