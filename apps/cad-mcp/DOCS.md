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

## Scope & Verification Semantics (v0.1.0)

v0.1.0 provides parametric B-Rep modeling and upstream geometric inspection primitives (`measure`, `validate`, `clearance`, `align_check`, `cross_sections`, `find_holes`, `find_bosses`, `diff_step`, `augura` printability checks, and `bank_candidate` atomic write-and-reimport STEP validity promotion).

Deterministic FDM manufacturing acceptance gates (all-layer `dz=0.20 mm` overhang and interior-ceiling bridge audits, general 3D minimum wall thickness, swept kinematic interference, and bore tolerance-stackup envelopes with material-specific profiles) are planned for a dedicated **v0.2.0** verification milestone.

## Resource Tuning

Each active CAD session runs in an isolated Python worker subprocess holding the OpenCascade kernel in RAM:
- `max_sessions` (default `2`) and `session_idle_timeout_seconds` (default `1800`) bound concurrent RAM usage.
- `exec_timeout_seconds` (default `120`) limits each individual `execute()` call.
- `memory_limit_mb` (default `2048`, `0` disables) caps worker heap via `RLIMIT_DATA`.
- `cpu_limit_seconds` (default `0` = disabled) sets a **cumulative lifetime** `RLIMIT_CPU` cap across the entire worker session — keep at `0` (relying on `exec_timeout_seconds`) for multi-part sessions with software Mesa VTK renders, or set high (e.g. `1800+`) if you want a hard session-lifetime ceiling.
