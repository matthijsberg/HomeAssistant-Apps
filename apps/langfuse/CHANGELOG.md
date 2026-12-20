# Changelog

All notable changes to the `Langfuse` Home Assistant Add-on will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.101.0] - 2026-12-20

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker from `v4.97.0` to `v4.101.0` (multi-arch `amd64`/`arm64`; includes `v4.98.0`–`v4.101.0` dashboard threshold coloring, custom topic facets, RBAC ContextResolver & ClickHouse query fixes)
- ⬆️ Update SeaweedFS from `v4.57` to `v4.58` (`chrislusf/seaweedfs:4.58`)

## 🛡️ Security

- 🛡️ Patches the Node.js 26 `JSON.parse` vulnerability (`Node 26.15.1`) and query AST literal SQL-injection hardening shipped in Langfuse `v4.98.0`–`v4.101.0`
- 🛡️ Removed unused `/usr/bin/tempio` Go 1.26.5 binary inherited from the Debian base image, permanently eliminating all base-image `tempio` Go stdlib CVEs (`CVE-2026-97044`, `CVE-2026-97047`, `CVE-2026-97048`, `CVE-2026-97049`, `CVE-2026-97053`)

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_7edddb49ae`, Verdict: CLEAN]
- 🏷️ Synchronized `Dockerfile`, `build.yaml`, and `config.yaml` to `v4.101.0`

## [4.97.0] - 2026-12-13

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to `v4.97.0` (latest published multi-arch container image on GHCR/Docker Hub; includes `v4.95.0`–`v4.97.0` audit log exports, versioned MCP widgets, topic clustering fixes, and AI gateway improvements; `v4.98.0` container images are not yet published upstream)
- ⬆️ Update SeaweedFS to `v4.57` (`chrislusf/seaweedfs:4.57`)
- ⬆️ Upgrade `golang-migrate` source builder to `golang:1.27.5-trixie`

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_5834592f9d`, Verdict: CLEAN]
- 🏷️ Synchronized `Dockerfile`, `build.yaml`, and `config.yaml` to `v4.97.0`

## [4.94.0] - 2026-12-06

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to `v4.94.0` (includes `v4.89.0`–`v4.94.0` features: multi-query dashboard widgets & formulas, AI gateway model access policies, group budgets/guardrails & response guardrails, S3 bucket encryption, public sharing confirmation, SCIM groups, and tracing metadata columns)
- ⬆️ Update SeaweedFS to `v4.56` (`chrislusf/seaweedfs:4.56`)

## 🛡️ Security

- 🛡️ Remediated CRITICAL/HIGH `cross-spawn` vulnerabilities (`CVE-2026-137197`, `CVE-2026-137198`, `CVE-2026-137199`) via upstream `langfuse-worker:4.94.0` (`cross-spawn@7.1.1`)
- 🛡️ Includes upstream `v4.92.0` media script OCI link withholding (`#20709`), RBAC viewer/member hardening (`#19383`), and Debian Trixie OS security package refresh

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_f569cd81b9`, Verdict: CLEAN]
- 🏷️ Synchronized `Dockerfile`, `build.yaml`, and `config.yaml` to `v4.94.0`

## [4.88.0] - 2026-11-29

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to v4.88.0 (includes v4.84.0–v4.88.0 features: org/instance public trace & session sharing disable, AI gateway redact guardrail action & unpriced usage alerts, MCP client capabilities on spans, ClickHouse Cloud JWT auth, sticky session navigation, and worker blob-export re-queue on shutdown)
- ⬆️ Update SeaweedFS to v4.55 (`chrislusf/seaweedfs:4.55`)

## 🛡️ Security

- 🛡️ Includes upstream v4.84.0 security fix capping sandbox bash `timeoutMs` at 120s (`langfuse/langfuse#20611`)
- 🛡️ Refreshed Debian Trixie OS security packages via `apt-get upgrade -y` during image build

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_b206f7d6c9, Verdict: CLEAN]
- 🏷️ Synchronized `Dockerfile`, `build.yaml`, and `config.yaml` to v4.88.0

## [4.83.0-1] - 2026-11-29

## 🛡️ Security & Hardening

- Added fail-fast `cd ... || exit 1` guards to `langfuse-web` and `langfuse-worker` s6-overlay service `run` scripts.
- Enforced `chmod 600 /data/secrets.env` unconditionally on every boot in `init_secrets.sh` and added explicit ShellCheck source directive in `redis/run`.

## [4.83.0] - 2026-11-22

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to v4.83.0 (includes GitHub Enterprise SSO SSRF fix in v4.82.0 PR #20164, MCP 2026-07-28 protocol revision, AI gateway per-key spend limits, and topics scatter view)
- ⬆️ Update SeaweedFS to v4.54 (`chrislusf/seaweedfs:4.54`)

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: rev_70f5855974, Verdict: CLEAN]

## [4.81.0] - 2026-11-16

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to v4.81.0 (includes 4.77.0–4.81.0 features, Vertex AI gateway support, and security/deps-upgrader maintenance)
- ⬆️ Sync SeaweedFS v4.53 and Go 1.27.4 source-built `golang-migrate` v4.20.1

## 🐛 Bug fixes

- 🐛 Search `/opt/langfuse-web-pristine` and `/opt/langfuse-worker` during `init_config.sh` and stage Prisma query engine into `/tmp/prisma-engines/` so worker and web start reliably regardless of `init-basepath` ordering

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (openrouter/z-ai/glm-5.3) [Job: rev_3d425edbfd / rev_fc06a7a7a8, Verdict: CLEAN]

## [4.76.0] - 2026-11-08

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Langfuse upstream web and worker to v4.76.0
- ⬆️ Update base image to Debian 13 Trixie (`ghcr.io/home-assistant/{arch}-base-debian:trixie`)
- ⬆️ Update PostgreSQL to v16 via official Debian Trixie repository (`trixie-pgdg`)

## 🚀 Features

- 🚀 Chronological session list view and session tab in trace peek view
- 🚀 Topics summaries, assignments and rules in public API and MCP
- 🚀 Searchable organization, project, and model switchers
- 🚀 Audit-log read-access events for tRPC traces, sessions, and scores

## 🐛 Bug fixes

- 🐛 Dynamic Prisma query engine library detection (`PRISMA_QUERY_ENGINE_LIBRARY`) resolving pnpm path shifts across versions
- 🐛 Fixed `@langfuse/native-linux-x64-gnu` module resolution on glibc Debian runtime, eliminating worker crash loop and constant CPU load

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_25bc18081f, Verdict: CLEAN]

## [4.72.3] - 2026-11-04

### Changed
- Migrated base image to Debian 13 Trixie (`ghcr.io/home-assistant/{arch}-base-debian:trixie`) with native glibc 2.41 and OpenSSL 3.0 runtime.
- Installed PostgreSQL 16 via official PostgreSQL Trixie repository (`trixie-pgdg`) to maintain 100% binary compatibility with existing `/data/postgres` data clusters.
- Configured explicit Prisma Query Engine library loading (`PRISMA_QUERY_ENGINE_LIBRARY`) for Langfuse Web and Worker.

### Fixed
- Fixed high constant CPU consumption caused by `langfuse-worker` crash loop missing `@langfuse/native-linux-x64-musl`. Native module `langfuse-native.linux-x64-gnu.node` now loads cleanly.
- Fixed HTTP 500 errors in `langfuse-web` caused by missing Prisma musl query engine.

## [4.72.2] - 2026-11-03

### Security
- Restricted ClickHouse user network scope strictly to loopback (`127.0.0.1` and `::1`) and revoked `access_management: 1` admin privileges in `users.d/langfuse.xml` following Mantis GLM-5.3 audit findings.
- Added Redis memory ceiling (`--maxmemory 512mb --maxmemory-policy allkeys-lru`) and enforced PostgreSQL buffer boundaries (`shared_buffers = 256MB`, `work_mem = 16MB`).
- Modernized options parsing in `init_config.sh` to use `jq` and sanitized fallback URL to generic Home Assistant address.
- Verified with Mantis Security Agent using GLM 5.3 (`z-ai/glm-5.3`).

## [4.72.1] - 2026-11-03

### Fixed
- Enforced strict ClickHouse memory caps via `max_server_memory_usage` and `users.d` query limits based on `clickhouse_memory_limit_mb` (default 4096 MB) to prevent host RAM exhaustion.
- Added `init-config` to `clickhouse` s6-overlay dependencies to ensure memory cap configs are written before server startup.
- Removed duplicate background `ha_sensor_reporter.js &` from `langfuse-worker/run`, resolving leaked orphaned node processes across worker restarts.

## [4.72.0] - 2026-11-02

### Changed
- Upgraded Langfuse upstream images to v4.72.0 (`ghcr.io/langfuse/langfuse:4` web and worker).
- Validated all s6-overlay service configurations, dual Nginx listeners, and Ingress routing.
- Passed pre-flight manifest and build schema validation tests.
- Verified OKF v0.2 knowledge bundle conformance.
- Security review pass completed via Mantis using Google Gemini 4 Argon (`gemini-4-argon`): Clean verdict.

## [4.0.0-1] - 2026-09-29

### Added
- Initial scaffolding and architecture for Langfuse v4 Home Assistant Add-on.
- Full multi-service architecture specification: PostgreSQL 16, ClickHouse 26.4, Redis 7.2, SeaweedFS (S3), Langfuse Web & Worker.
- Dynamic optional port mapping (`ports: 3000/tcp: null`) allowing Ingress-only default or user-defined LAN exposure.
- Open Knowledge Format (OKF v0.2) architectural knowledge bundle in `knowledge/`.
- Automated pre-commit linting, manifest verification (`scripts/test_config.py`), and secret scanning (`scripts/security_audit.sh`).
- Cold backup integration (`backup: cold`) and 120s graceful shutdown timeout (`timeout: 120`).
- Automated 30-day data retention engine specification.
