# Changelog

## [6.0.27-0] - 2026-12-30 (Early Access Target)

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Upgraded target **UniFi OS Server** installer from `6.0.24` to `6.0.27` (`amd64` & `arm64`, SHA-256 verified), bundling **Identity Sync Service `1.8.10`** and Debian Trixie security packages (`dbus 1.16.6-0+deb13u1`, `glibc 2.41-12+deb13u6`, `openssl 3.5.10-1~deb13u1`, `zstd 1.5.7+dfsg-1+deb13u1`, `shadow 1:4.17.5-0+deb13u1`, `sudo 1.9.16p2-3+deb13u9`)
- ⬆️ Upgraded bundled **UniFi Network Application** from `11.1.61-38169-1` to `11.1.69-38193-1` (`amd64` & `arm64`, SHA-256 verified) while preserving **UniFi InnerSpace `1.4.3`** and **Eclipse Temurin 25 JRE `25.0.5.1.0+2-0`**
- ⬆️ Upgraded bundled **UniFi Matter Controller** from `1.0.3` to `1.0.4` (`amd64` & `arm64`, SHA-256 verified)

## 🐛 Bug fixes

- 🐛 Enabled static `unifi-init.service` in `rootfs/run.sh` (`multi-user.target.wants/`) as required by UniFi Network `11.1.65+` privileged setup split
- 🐛 Extended `scripts/patch_systemctl.py` (`systemctl3.py`) to support non-root `--system` status reads in `/run`, `systemctl show --value`, and `Type=notify` `ActiveState=active` updates on `READY=1`
- 🐛 Enforced IPv4 (`--ipv4 --retry 3`) and `Acquire::ForceIPv4=true` during `Dockerfile` build downloads and `apt-get` security upgrades

## 🛡️ Security

- 🛡️ Remediated **Ubiquiti Security Advisory Bulletin 075** (`CVE-2026-162355`, `CVE-2026-162356`, `CVE-2026-162357`, `CVE-2026-162358`, `CVE-2026-162359`, `CVE-2026-162360`, `CVE-2026-162361`, `CVE-2026-162363`, `CVE-2026-162364`) via **UniFi OS Server `6.0.27`**

## 🧰 Maintenance

- 🧰 Removed expired `11.0.99` `ace.jar` vendor entries from `.trivyignore.yaml` and updated `tools/maintenance/` to surface subcomponent FUS updates and Adoptium Temurin 25 JRE updates in weekly reports
- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_bb032c18d0`, Verdict: CLEAN]

## [6.0.24-0] - 2026-12-13 (Early Access Target)

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Upgraded target **UniFi OS Server** installer from `6.0.21` to `6.0.24` (`amd64` & `arm64`, SHA-256 verified) while preserving bundled **UniFi Network `11.1.61-38169-1`**, **UniFi Matter Controller `1.0.3`**, **UniFi InnerSpace `1.4.3`**, and **Eclipse Temurin 25 JRE `25.0.5.1.0+2-0`**

## 🛡️ Security

- 🛡️ Upgraded Debian Trixie D-Bus packages (`dbus`, `dbus-bin`, `dbus-daemon`, `dbus-session-bus-common`, `dbus-system-bus-common`, `libdbus-1-3` to `1.16.6-0+deb13u1`) inside the UniFi OS rootfs, remediating all 6 HIGH `CVE-2026-143951` alerts

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_5834592f9d`, Verdict: CLEAN]

## [6.0.21-6] - 2026-12-06 (Early Access Target)

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Upgraded bundled **UniFi Network Application** from `11.0.104-37279-1` to `11.1.61-38169-1` (`amd64` & `arm64`, SHA-256 verified)
- ⬆️ Upgraded bundled **UniFi Matter Controller** from `1.0.2` to `1.0.3` (`amd64` & `arm64`, SHA-256 verified)
- ⬆️ Upgraded bundled **Eclipse Temurin 25 JRE** from `25.0.0.0.0+36-0` to `25.0.5.1.0+2-0` (`amd64` & `arm64`, SHA-256 verified, required by UniFi Network `11.1.61`)

## 🛡️ Security

- 🛡️ Upgraded Debian Trixie OpenSSL packages (`openssl`, `openssl-provider-legacy`, `libssl3t64` from `3.5.7-1~deb13u3` to `3.5.10-1~deb13u1`) inside the UniFi OS rootfs, remediating HIGH `CVE-2026-124709` and `CVE-2026-107494`

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_f569cd81b9`, Verdict: CLEAN]

## [6.0.21-5] - 2026-11-29 (Early Access Target)

## What’s changed

## 🛡️ Security

- 🛡️ Upgraded Debian Trixie OS security packages inside the UniFi OS rootfs (`zstd`, `libzstd1`, `libkrb5support0`, `libkrb5-3`, `libk5crypto3`, `libgssapi-krb5-2`, `passwd`, `login.defs`, `libc6`, `libc-bin`, `libc-l10n`, `locales`, `libnghttp2-14`, `libfreetype6`, `patch`), remediating 40+ OS CVEs including HIGH `CVE-2026-124851`, `CVE-2026-71200`, `CVE-2026-71199`, and `CVE-2026-119079`

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_b206f7d6c9, Verdict: CLEAN]

## [6.0.21-4] - 2026-11-22 (Early Access Target)
- Upgraded Debian Trixie `sudo` (`1.9.16p2-3+deb13u2` -> `1.9.16p2-3+deb13u5`) during image build to remediate `CVE-2026-96512`.

## [6.0.21-3] - 2026-11-22 (Early Access Target)
- Upgraded bundled UniFi Network Application from `11.0.99-37236-1` to `11.0.104-37279-1` and UniFi Matter Controller from `1.0.0` to `1.0.2` via SHA-256 verified build-time `.deb` installation (`amd64` & `aarch64`).
- Verified clean security diff review via Mantis Security Agent (`rev_70f5855974`, Verdict: CLEAN).

## [6.0.21-2] - 2026-11-17 (Early Access Target)
- Hardened Home Assistant host mounts in `config.yaml` from `ssl:rw` and `share:rw` to read-only (`ssl:ro`, `share:ro`).
- Enforced `0600` permissions on all persisted TLS private keys (`*.key`) in `/data/uos_storage/unifi-core/config/` via `rootfs/run.sh` and `uos-supervisor-shim.mjs`.
- Upgraded Debian Trixie security packages (`apt`, `libapt-pkg7.0`, `zlib1g`) in `Dockerfile` during image build (`CVE-2026-109518`, `CVE-2026-85091`).
- Added dedicated GitHub Actions CI & Trivy container image security workflow (`.github/workflows/addon-unifi-os-server.yml`).

## [6.0.21-1] - 2026-11-16 (Early Access Target)
- Upgraded bundled UniFi Network Application from `10.6.109` to `11.0.99-37236-1` along with required `unifi-matter-controller` (`1.0.0`) via SHA-256 verified build-time `.deb` installation (`amd64` & `aarch64`).
- Added bundled UniFi InnerSpace (`1.4.3`) gated by a new `enable_innerspace` option (default `false`) with persistent `/data/unifi-innerspace` storage.
- Configured Ubiquiti Firmware Update Service (`fw-update.ui.com`) upstream polling in `maintenance.yaml` and `tools/maintenance/` across `unifi-os-server`, `unifi`, `unifi-innerspace`, and `unifi-matter-controller`, and documented component requirements in `PRD.md`.

## [6.0.21-0] - 2026-11-16 (Early Access Target)

### Changed
- Upgraded target installer to UniFi OS Server `6.0.21` EA (`amd64` and `arm64` SHA-256 checksums verified), bundling UniFi Network `10.6.109` and Identity Sync `1.8.8`.
- Isolated UniFi OS Server backups under `/backup/unifi-os-server/` (preventing collisions with legacy `/backup/unifi/`) while selecting the newest `.unf` backup by mtime for dropzone auto-restore.
- Added `scripts/extract_oci.py` (Python `zipfile` + whiteout-aware OCI extraction) to handle SFX installer extra-bytes cleanly.
- Added `systemd-dbus-shim.py` (`org.freedesktop.systemd1` D-Bus shim backed by `systemctl3.py`), D-Bus daemon startup, PostgreSQL 14 cluster init (`14-main` + `14-apps`), `unifi-mongodb.service` enablement, UUIDv5 `uos_uuid` generation, and `443/tcp -> 11443` port mapping.
- Added `uos-supervisor-shim.mjs` (UCP4 `/api/ws/supervisor` client using `@ubnt/ucp4`) and `MainPID` `/proc` liveness check in `systemd-dbus-shim.py` so `unifi-core` reaches `deviceState: notSetup` with `network.info.isReadyForSetup: true` and `GET /api/backup/setup/has-legacy-net` returns HTTP 200.
- Added `use_ha_ssl` (default `true`) synced by `uos-supervisor-shim.mjs` via `unifi-core`'s official `userCertificates` IPC API (supporting RSA & ECDSA `/ssl` certificates with automatic fallback to UniFi's built-in self-signed certificate when disabled or invalid); renamed app to `UniFi OS - Early Access`, documented tester callout in `README.md`, and removed personal/local paths.
- Disabled UniFi OS and application in-container auto-update schedules (`firmware.yaml` and `apps.userPrefs.yaml`) on startup so updates remain managed exclusively by Home Assistant.

## [6.0.19-0] - 2026-11-05 (Early Access Target)

### Added
- Activated `config.yaml` for UniFi OS Server 6.0.19 Early Access release.
- Added multi-stage `Dockerfile` extracting official Ubiquiti OCI image from Debian Trixie base (`ghcr.io/home-assistant/{arch}-base-debian:trixie`).
- Added `rootfs/run.sh` entrypoint supporting cgroups v2 dynamic memory auto-scaling, `/data/uos_storage` persistence, universal `.unf` dropzone auto-restore, and PostgreSQL 16 pre-seeding.
- Added `rootfs/usr/local/bin/uos-diagnostics` service status utility.
- Added store branding assets `icon.png` (512x512) and `logo.png` (1280x640).
- Updated `build.yaml` with verified SHA256 checksums for `amd64` and `aarch64`.

## [0.1.0] - 2026-10-16 (Staged)

### Added
- Initial HA App scaffolding, PRD, OKF v0.2 knowledge bundle, and automated test suite for UniFi OS Server 6.0+ & UniFi Network 11+.
- Staged as `config.yaml.disabled` pending Ubiquiti's official release of UniFi OS Server 6.0.
