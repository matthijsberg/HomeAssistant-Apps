# Changelog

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
