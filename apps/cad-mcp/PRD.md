# CAD Headless MCP — PRD & Architecture (v0.1.0)

## 1. Objective
Provide a lightweight, headless **build123d (OpenCascade) Mechanical CAD Streamable HTTP MCP Server** packaged as a generic, open-source Home Assistant App (`slug: cad_mcp`). Enables AI agents on Home Assistant OS (such as Hermes Agent) to build, measure, inspect, validate, clearance-check, diff, render, and export functional mechanical 3D parts (STEP, STL, 3MF, DXF, SVG) — including importing PCB STEP models produced by `kicad-mcp` — without running any desktop GUI or VNC server.

## 2. Core Capabilities (v0.1.0 Foundation)
- **Upstream Engine (`pzfreo/build123d-mcp`):** Persistent OpenCascade (`build123d` + `cadquery-ocp-novtk`) sessions isolated in worker subprocesses with `execute()`, `execute_file()`, `measure()`, `validate()`, `clearance()`, `align_check()`, `cross_sections()`, `find_holes()`, `find_bosses()`, `find_countersinks()`, `inspect_features()`, `diff_step()`, `edit_feature()`, `render_view()` (headless VTK PNG + HLR SVG/DXF), `export()`, and `bank_candidate()` (atomic write-and-reimport STEP validity promotion).
- **Pinned Companion Packages:** `build123d==0.13.0`, `bd-warehouse==0.4.0` (threads, fasteners, bearings, gears), `augura==0.1.8` (printability analysis), `specify-core==0.1.18` (STEP feature recognition & revision diffing), and `vtk==9.7.3`.
- **Cross-App PCB Co-Design:** Mounts `/share` with separate read/write (`workspace_root` `/share/cad`, `allowed_roots`) and read-only (`allowed_read_roots`, default `["/share/kicad"]`) roots so mechanical enclosures can import KiCad STEP assemblies without allowing writes into `/share/kicad`. Return artifacts (enclosure STEP / board-outline DXF) are written to `/share/cad` for `kicad-mcp` to read.
- **Workspace Discovery Helper (`cad_workspace_info`):** Authenticated read-only MCP tool reporting active roots, path aliases, and available CAD/STEP files.

## 3. Planned v0.2.0 Verification Milestone (Out of Scope for v0.1.0)
Upstream v0.1.0 provides B-Rep modeling and single-model inspection primitives, NOT complete FDM manufacturing acceptance gates. Planned v0.2.0 adds deterministic, versioned verification gates with explicit machine/material profiles (e.g. PETG HF, TPU 68D, PLA-CF) returning structured JSON pass/fail reports:
- All-layer (`dz=0.20 mm`) closed-contour, overhang, and interior-ceiling bridge audits (`trimesh` + `shapely` + `numpy`).
- General 3D minimum wall-thickness checks against nozzle/material bounds.
- Swept kinematic & assembly-insertion interference checks.
- Parametric bore/clearance tolerance-stackup envelopes (min/nom/max).

## 4. Architecture & Security
- **Base OS:** `python:3.12-slim-bookworm` (`init: false`, `amd64` + `aarch64`) with minimal headless `xvfb` + Mesa software OpenGL (`LIBGL_ALWAYS_SOFTWARE=1`) for `build123d-mcp`'s on-demand VTK offscreen rendering.
- **Pure ASGI Gateway (`CadMcpGatewayApp`):** Exposes minimal unauthenticated `GET /health` (using `find_spec("vtk")` without loading VTK into parent RAM) and mandatory constant-time UTF-8 byte Bearer token auth (`secrets.compare_digest`) on `/mcp` without `BaseHTTPMiddleware` buffering. Rejects non-HTTP/non-lifespan scopes (e.g. `websocket`), strips `CAD_MCP_BEARER_TOKEN` from `os.environ` before spawning workers, and refuses startup on empty token unless `CAD_MCP_ALLOW_NO_AUTH=1`.
- **Fail-Closed Parent + Worker Path Policy:** `WorkspacePathGuard` enforces longest-prefix-first `path_aliases`, symlink-safe `os.path.realpath()` jailing, explicit read-only root protection (even when nested under a broader write root), and `read_only` mode across BOTH `build123d_mcp.tools._paths` AND `build123d` direct exporters/importers (`export_step`, `export_stl`, `import_step`, `Mesher.read/write`, etc.; `export_to_pcbway` disabled). Installed via `CAD_MCP_PATH_POLICY_JSON` + fail-closed `/opt/venv/.../sitecustomize.py` (`sys.exit(1)` on error).
- **Sandbox & Resource Bounds:** Retains `build123d-mcp`'s AST + restricted-builtins `execute()` sandbox, removes `install_skill`, enforces per-call `exec_timeout_seconds`, worker `memory_limit_mb` (`RLIMIT_DATA`), optional cumulative lifetime `cpu_limit_seconds` (default `0` = disabled), and `max_sessions` + idle reaping. Ephemeral `TMPDIR` lives under `/tmp/cad-mcp` so HA backups stay lean.
- **DNS-Rebinding Protection:** Enabled with explicit `allowed_hosts` (`localhost:*`, `127.0.0.1:*`, `[::1]:*`, `local-cad-mcp`, dynamically detected container hostname for GitHub repo installs, plus optional user entries).

## 5. Versioning & Release Lifecycle
- SemVer single source of truth in `src/cad_mcp_app/__init__.py` (`0.1.0`), mirrored in `config.yaml`, `pyproject.toml`, `CHANGELOG.md`, `README.md`, and `DOCS.md`.
- Local-first staging to `/addons/cad-mcp/`, live build on HAOS, runtime verification, real Streamable HTTP MCP smoke test (including STEP/STL/3MF and `execute()` exporter denial), Mantis security diff review, and Council review before Git commit/push.
