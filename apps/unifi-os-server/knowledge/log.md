# OKF v0.2 Knowledge Audit Log — unifi_os_server

- **2026-11-05T09:48:00Z** — `rev_31d890493b`
  - Target: `apps/unifi-os-server/` (v6.0.19-0 EA activation)
  - Diff Snapshot: `diff:74ae20f44964`
  - Reviewer: Mantis Security Agent (Gemini 4 Argon)
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, least-privilege NET_ADMIN/NET_RAW verified).

- **2026-11-16T20:05:00Z** — `rev_e8c2fc64ed`
  - Target: `apps/unifi-os-server/` (v6.0.21-0 EA live HAOS build + D-Bus/PG14/MongoDB/UUIDv5 runtime fixes)
  - Diff Snapshot: `diff:a5d2264d39b2`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 40.4 KB diff scanned).

- **2026-11-16T20:28:00Z** — `rev_ae9f4fe171`
  - Target: `apps/unifi-os-server/` (UCP4 supervisor shim + MainPID /proc liveness check)
  - Diff Snapshot: `diff:d89fe3137463`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 7.2 KB diff scanned).

- **2026-11-16T21:30:00Z** — `rev_bb0ec9595c`
  - Target: `apps/unifi-os-server/` (HA SSL integration via `userCertificates` IPC API, Early Access rename, PII/path hygiene)
  - Diff Snapshot: `diff:820a8a044fc6`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 13.4 KB diff scanned).

- **2026-11-16T21:42:00Z** — `rev_bf51850b9f`
  - Target: `apps/unifi-os-server/` (Disable in-container UniFi OS / application auto-update schedules on startup)
  - Diff Snapshot: `diff:b9170aaac3db`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 3.9 KB diff scanned).

- **2026-11-16T22:35:00Z** — `rev_240fa4c1aa`
  - Target: `apps/unifi-os-server/` + `tools/maintenance/` (v6.0.21-1: UniFi Network 11.0.99-37236-1, Matter Controller 1.0.0, optional InnerSpace 1.4.3, systemctl3.py PermissionsStartOnly patch, and Ubiquiti FUS upstream polling)
  - Diff Snapshot: `diff:45cf9e0b2acd`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 21.3 KB diff scanned).

- **2026-11-17T06:41:00Z** — `rev_fd14f97222`
  - Target: `apps/unifi-os-server/` + `.github/workflows/addon-unifi-os-server.yml` (v6.0.21-2: read-only `/ssl` and `/share` mounts, `0600` TLS private key enforcement, and Trivy container image CI gate)
  - Diff Snapshot: `diff:8f36f3084ea5`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets, 5.7 KB diff scanned).

- **2026-11-22T10:35:00Z** — `rev_70f5855974`
  - Target: `apps/unifi-os-server/` (v6.0.21-3: UniFi Network 11.0.104-37279-1 + UniFi Matter Controller 1.0.2 via SHA-256 verified `.deb` updates)
  - Diff Snapshot: `diff:6eb84b0979c4`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets).

- **2026-11-22T19:00:00Z** — OS Security Patch (v6.0.21-4)
  - Target: `apps/unifi-os-server/` (v6.0.21-4: Debian Trixie `sudo` security upgrade `CVE-2026-96512`)
  - Verification: Pre-flight tests + live HAOS rebuild verified.

- **2026-12-06T12:43:00Z** — `rev_f569cd81b9`
  - Target: `apps/unifi-os-server/` (v6.0.21-6: Temurin 25 JRE `25.0.5.1.0+2-0`, UniFi Network `11.1.61-38169-1`, UniFi Matter Controller `1.0.3` via SHA-256 verified `.deb` updates, and Debian Trixie OpenSSL `3.5.10-1~deb13u1` upgrade for `CVE-2026-124709` / `CVE-2026-107494`)
  - Diff Snapshot: `diff:b5f2edaf6a99`
  - Reviewer: Mantis Security Agent (`gemini-4-argon`)
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets; live HAOS build + `/api/system` HTTP 200 verified).

- **2026-12-13T10:25:00Z** — `rev_5834592f9d`
  - Target: `apps/unifi-os-server/` (v6.0.24-0: UniFi OS Server `6.0.24` installer for `amd64` & `arm64` SHA-256 verified + Debian Trixie D-Bus `1.16.6-0+deb13u1` upgrade remediating HIGH `CVE-2026-143951`)
  - Diff Snapshot: `diff:2bf9981239a5`
  - Reviewer: Mantis Security Agent
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets).

- **2026-12-30T13:25:00Z** — `rev_bb032c18d0`
  - Target: `apps/unifi-os-server/`, `tools/maintenance/`, `.trivyignore.yaml` (v6.0.27-0: UniFi OS Server `6.0.27` for SAB-075 remediation + UniFi Network `11.1.69-38193-1` + Matter Controller `1.0.4` + `unifi-init.service` & `systemctl3.py` `--value`/non-root/`notify` patches)
  - Diff Snapshot: `diff:f4fa00aec0ae`
  - Reviewer: Mantis Security Agent (`gemini-4-argon`)
  - Verdict: **CLEAN** (0 CWE findings, 0 secrets; live HAOS build + `uos-diagnostics` active + `/api/system` HTTP 200 verified).
