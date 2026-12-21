# CAD Headless MCP

Headless **build123d (OpenCascade) Mechanical CAD Streamable HTTP MCP server** for Home Assistant OS, wrapping [pzfreo/build123d-mcp](https://github.com/pzfreo/build123d-mcp) with Home Assistant security guardrails, separate read/write and read-only workspace roots, and headless VTK rendering.

## Connecting an MCP Client

- **Internal Supervisor DNS URL:**
  - Local `/addons/` install: `http://local-cad-mcp:8000/mcp`
  - GitHub repository install: `http://<repo-hash>-cad-mcp:8000/mcp` (visible in the add-on **Info** tab as **Hostname**; automatically permitted by DNS-rebinding protection at startup)
- **Health Endpoint (unauthenticated):** `http://<hostname>:8000/health`
- **Authentication:** `Authorization: Bearer <token>`

If `bearer_token` is left empty in the add-on configuration, a persistent 256-bit hex token is generated on first boot at `/data/bearer_token.txt` (permissions `0600`).

### Example Hermes Agent MCP Configuration

```yaml
mcp_servers:
  cad:
    url: http://local-cad-mcp:8000/mcp
    headers:
      Authorization: Bearer <your-token>
    timeout: 240
    connect_timeout: 30
```

## Workspace & KiCad Co-Design

By default:
- **Read/Write (`workspace_root` & `allowed_roots`):** `/share/cad`
- **Read-Only (`allowed_read_roots`):** `/share/kicad`

Both MCP file tools and `build123d` direct exporters/importers (`export_step`, `export_stl`, `import_step`, `Mesher`, etc.) are guarded across parent and worker subprocesses:
- Importing PCB `.step` exports from `kicad-mcp` (`import_cad_file("/share/kicad/my_board.step", "pcb")`) is allowed.
- Write permissions follow a **most-specific matching canonical root** policy, with read-only winning on equal depth (for example: `/share/kicad` stays read-only even if `/share` is writable; if `/share` is read-only and `/share/cad` is writable, writes are allowed under `/share/cad` only; if the same canonical directory appears in both lists, writes are denied).
- **Return path to KiCad:** Export mechanical enclosure STEP or board-outline DXF files into `/share/cad` and grant `kicad-mcp` read access to `/share/cad` if KiCad needs to import mechanical outlines.

If a sibling add-on references files under a different mount prefix, configure `path_aliases` (for example `from: /config/projects`, `to: /addon_configs/local_hermes_agent/projects`) and add the target directory to `allowed_roots` or `allowed_read_roots`.

## Deterministic Mechanical & FDM Verification Gates (v0.2.0)

In addition to upstream `build123d-mcp` modeling and B-Rep inspection primitives (`measure`, `validate`, `clearance`, `align_check`, `cross_sections`, `find_holes`, `find_bosses`, `diff_step`, `augura`, and `bank_candidate`), v0.2.0 provides four read-only deterministic verification tools executed in bounded subprocesses:

- **`audit_fdm_printability`:** Exact all-layer (`dz=0.20 mm` default, fails explicitly above `CAD_MCP_MAX_AUDIT_LAYERS=1500` rather than silently decimating) watertightness, body count, bed contact, floating islands, cantilevered overhang step-out/angle, anchored interior bridges/ceilings (classified separately from cantilevers using true support-to-support span), single-nozzle morphological opening survival (catches attached thin fins/necks; scales with `nozzle_mm`), exact hole-wall thickness, and sampled local wall thickness.
  - Built-in profiles: `generic_fdm_04`, `pla`, `pla_matte`, `pla_cf`, `petg`, `petg_hf`, `tpu_68d`, `tpu_95a`, `asa`, `abs`.
  - Optional `rules_path` (`dfm_rules.yaml`, bounded to 256 KiB) overrides `defaults` and/or `profiles.<name>`.
- **`check_swept_interference`:** Discrete **sampled-pose** linear (`translate`) and rotational (`rotate`) interference & clearance audit (reports `pose_step_size` and notes discrete-pose limits). Uses exact OCCT B-Rep boolean `intersect` + `distance_to` per pose for STEP inputs (`occt_brep_sampled_poses`), or watertight containment + full edge-crossing + deterministic subdivided surface proximity with certified mesh covering radius (`max_edge / sqrt(3)`, plus STEP tessellation deflection in mixed inputs) for STL/3MF inputs (`trimesh_sampled_proximity`, warning on non-watertight meshes).
- **`check_tolerance_stackup`:** Cylindrical bore fit stackup evaluating tightest (MMC), nominal, and loosest (LMC) diametral clearances against measured part OD and XY print tolerance.
- **`run_mechanical_verification`:** Runs all configured part DFM audits, sampled-pose interference sweeps, and bore tolerance-stackup checks in one non-blocking async call (dedicated `ThreadPoolExecutor(max_workers=2)` via `loop.run_in_executor` -> isolated allowlisted-env subprocess) and returns a unified `pass / warn / fail` JSON gate report with prioritized `action_items`.

## Resource Tuning

Each active CAD session runs in an isolated Python worker subprocess holding the OpenCascade kernel in RAM:
- `max_sessions` (default `2`) and `session_idle_timeout_seconds` (default `1800`) bound concurrent RAM usage.
- `exec_timeout_seconds` (default `120`) limits each individual `execute()` call.
- `memory_limit_mb` (default `2048`, `0` disables) caps worker heap via `RLIMIT_DATA`.
- `cpu_limit_seconds` (default `0` = disabled) sets a **cumulative lifetime** `RLIMIT_CPU` cap across the entire worker session — keep at `0` (relying on `exec_timeout_seconds`) for multi-part sessions with software Mesa VTK renders, or set high (e.g. `1800+`) if you want a hard session-lifetime ceiling.
