ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-debian:trixie
FROM ${BUILD_FROM} AS extractor

ARG TARGETARCH
ARG INSTALLER_URL_AMD64="https://fw-download.ubnt.com/data/unifi-os-server/e092-linux-x64-6.0.24-505c8a4f-4ea0-58f5-8d6b-51c934151388.24-x64"
ARG INSTALLER_SHA256_AMD64="521b5ba4c627ad8a67e847a7bc935927db98892c2f93188a8f88f803df1cbcd4"
ARG INSTALLER_URL_ARM64="https://fw-download.ubnt.com/data/unifi-os-server/35c8-linux-arm64-6.0.24-9879694c-4a03-5aaf-97fd-5882a7b19704.24-arm64"
ARG INSTALLER_SHA256_ARM64="4326751100c0183d9e6703d6f16db752673a7ce5af2e0472b970e153a5f5b829"
ARG MATTER_URL_AMD64="https://fw-download.ubnt.com/data/unifi-matter-controller/d60e-uos-deb13-amd64-1.0.3-947bcc79-8f91-5e3b-af36-0c5ba09f14ab.deb"
ARG MATTER_SHA256_AMD64="e13e0ec75340a0bcb56b900c55663382411915c57a89449677a1e1eb11b19186"
ARG MATTER_URL_ARM64="https://fw-download.ubnt.com/data/unifi-matter-controller/eb62-uos-deb13-arm64-1.0.3-120f89db-e92f-5bb4-87ef-31831a040fba.deb"
ARG MATTER_SHA256_ARM64="5dd37fec7ba255fe750488e5adce9dd23cb633984bd78866abdb4f7de8893df2"
ARG NETWORK_URL_AMD64="https://fw-download.ubnt.com/data/unifi/80d2-uos-deb13-amd64-11.1.61-38169-1-8703feb2-9c14-5685-8c5f-6e306d29d752.deb"
ARG NETWORK_SHA256_AMD64="3f83b641128fac9f8ef7516ad2d42cb7d329a5b88ce7cba7689bb0fd733ba1c2"
ARG NETWORK_URL_ARM64="https://fw-download.ubnt.com/data/unifi/d53b-uos-deb13-arm64-11.1.61-38169-1-85fe95bf-3fac-5771-a2d2-eec31f63b656.deb"
ARG NETWORK_SHA256_ARM64="3f83b641128fac9f8ef7516ad2d42cb7d329a5b88ce7cba7689bb0fd733ba1c2"
ARG INNERSPACE_URL_AMD64="https://fw-download.ubnt.com/data/unifi-innerspace/e900-uos-deb13-amd64-1.4.3-a5191e93-2e87-48eb-9b69-4f68d7ad1923.deb"
ARG INNERSPACE_SHA256_AMD64="68c97fba9300c39412691ef0bc04c8a08aa83b66b6fc67da5a1969c904eb3c61"
ARG INNERSPACE_URL_ARM64="https://fw-download.ubnt.com/data/unifi-innerspace/6e65-uos-deb13-arm64-1.4.3-a59063b0-083a-41e5-89ff-120989a7e07d.deb"
ARG INNERSPACE_SHA256_ARM64="27cd32b509fbd3a0a5197b95d2a836e18a3fbb9681873d4122f276afc8ea6e98"
ARG TEMURIN_URL_AMD64="https://packages.adoptium.net/artifactory/deb/pool/main/t/temurin-25/temurin-25-jre_25.0.5.1.0+2-0_amd64.deb"
ARG TEMURIN_SHA256_AMD64="6b49259e57f124c13913db2aa0a79cdc9a2079d3fa8c9f14f4db9b5067f143fc"
ARG TEMURIN_URL_ARM64="https://packages.adoptium.net/artifactory/deb/pool/main/t/temurin-25/temurin-25-jre_25.0.5.1.0+2-0_arm64.deb"
ARG TEMURIN_SHA256_ARM64="e9b54972b71fbf19365017a821197d0ef6320d691c6b255ffcf7a9d8a172fe90"

SHELL ["/bin/bash", "-Eeuo", "pipefail", "-c"]

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    unzip \
    jq \
    ca-certificates \
    python3 \
    tar \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# 1. Download official Ubiquiti UniFi OS Server installer matching architecture
RUN if [ "${TARGETARCH:-amd64}" = "arm64" ]; then \
        INSTALLER_URL="${INSTALLER_URL_ARM64}"; \
        EXPECTED_SHA256="${INSTALLER_SHA256_ARM64}"; \
    else \
        INSTALLER_URL="${INSTALLER_URL_AMD64}"; \
        EXPECTED_SHA256="${INSTALLER_SHA256_AMD64}"; \
    fi; \
    echo "Downloading installer from ${INSTALLER_URL}..."; \
    curl -sSL -o installer.bin "${INSTALLER_URL}"; \
    echo "${EXPECTED_SHA256}  installer.bin" | sha256sum -c -

# 2. Extract embedded OCI image and flatten layers into /rootfs
COPY scripts/extract_oci.py /build/extract_oci.py
RUN python3 /build/extract_oci.py && rm -rf /build

# 3. Install docker-systemctl-replacement (systemctl3.py) to manage services without cgroups v2 failure
COPY scripts/patch_systemctl.py /build/patch_systemctl.py
RUN rm -f /rootfs/usr/bin/systemctl /rootfs/sbin/init /rootfs/usr/sbin/init && \
    curl -sSL -o /rootfs/usr/bin/systemctl \
    https://raw.githubusercontent.com/gdraheim/docker-systemctl-replacement/master/files/docker/systemctl3.py && \
    chmod 755 /rootfs/usr/bin/systemctl && \
    python3 /build/patch_systemctl.py && rm -rf /build && \
    if [ -L /rootfs/sbin ]; then ln -sf /usr/bin/systemctl /rootfs/usr/sbin/init; else mkdir -p /rootfs/sbin && ln -sf /usr/bin/systemctl /rootfs/sbin/init; fi

# 3b. Upgrade bundled Temurin 25 JRE (25.0.5.1), UniFi Network (11.1.61) + Matter Controller (1.0.3) and install InnerSpace (1.4.3)
RUN if [ "${TARGETARCH:-amd64}" = "arm64" ]; then \
        MATTER_URL="${MATTER_URL_ARM64}"; MATTER_SHA="${MATTER_SHA256_ARM64}"; \
        NETWORK_URL="${NETWORK_URL_ARM64}"; NETWORK_SHA="${NETWORK_SHA256_ARM64}"; \
        INNERSPACE_URL="${INNERSPACE_URL_ARM64}"; INNERSPACE_SHA="${INNERSPACE_SHA256_ARM64}"; \
        TEMURIN_URL="${TEMURIN_URL_ARM64}"; TEMURIN_SHA="${TEMURIN_SHA256_ARM64}"; \
    else \
        MATTER_URL="${MATTER_URL_AMD64}"; MATTER_SHA="${MATTER_SHA256_AMD64}"; \
        NETWORK_URL="${NETWORK_URL_AMD64}"; NETWORK_SHA="${NETWORK_SHA256_AMD64}"; \
        INNERSPACE_URL="${INNERSPACE_URL_AMD64}"; INNERSPACE_SHA="${INNERSPACE_SHA256_AMD64}"; \
        TEMURIN_URL="${TEMURIN_URL_AMD64}"; TEMURIN_SHA="${TEMURIN_SHA256_AMD64}"; \
    fi; \
    curl -fsSL -o /rootfs/tmp/temurin.deb "${TEMURIN_URL}" && echo "${TEMURIN_SHA}  /rootfs/tmp/temurin.deb" | sha256sum -c - && \
    curl -fsSL -o /rootfs/tmp/matter.deb "${MATTER_URL}" && echo "${MATTER_SHA}  /rootfs/tmp/matter.deb" | sha256sum -c - && \
    curl -fsSL -o /rootfs/tmp/unifi.deb "${NETWORK_URL}" && echo "${NETWORK_SHA}  /rootfs/tmp/unifi.deb" | sha256sum -c - && \
    curl -fsSL -o /rootfs/tmp/innerspace.deb "${INNERSPACE_URL}" && echo "${INNERSPACE_SHA}  /rootfs/tmp/innerspace.deb" | sha256sum -c - && \
    printf '#!/bin/sh\nexit 101\n' > /rootfs/usr/sbin/policy-rc.d && chmod 755 /rootfs/usr/sbin/policy-rc.d && \
    mv /rootfs/etc/dpkg/dpkg.cfg.d/015-ubnt-dpkg-status /rootfs/tmp/015-ubnt-dpkg-status.bak && \
    mv /rootfs/etc/dpkg/dpkg.cfg.d/020-ubnt-dpkg-cache /rootfs/tmp/020-ubnt-dpkg-cache.bak && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs dpkg -i --force-confold /tmp/temurin.deb /tmp/matter.deb /tmp/unifi.deb /tmp/innerspace.deb && \
    cp -L /etc/resolv.conf /rootfs/etc/resolv.conf && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs apt-get update && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs apt-get install -y --only-upgrade --no-install-recommends \
        apt libapt-pkg7.0 zlib1g sudo zstd libzstd1 \
        libkrb5support0 libkrb5-3 libk5crypto3 libgssapi-krb5-2 \
        passwd login.defs libc6 libc-bin libc-l10n locales \
        libnghttp2-14 libfreetype6 patch \
        openssl openssl-provider-legacy libssl3t64 \
        dbus dbus-bin dbus-daemon dbus-session-bus-common dbus-system-bus-common libdbus-1-3 && \
    rm -rf /rootfs/var/lib/apt/lists/* /rootfs/etc/resolv.conf && \
    mv /rootfs/tmp/015-ubnt-dpkg-status.bak /rootfs/etc/dpkg/dpkg.cfg.d/015-ubnt-dpkg-status && \
    mv /rootfs/tmp/020-ubnt-dpkg-cache.bak /rootfs/etc/dpkg/dpkg.cfg.d/020-ubnt-dpkg-cache && \
    rm -f /rootfs/tmp/temurin.deb /rootfs/tmp/matter.deb /rootfs/tmp/unifi.deb /rootfs/tmp/innerspace.deb /rootfs/usr/sbin/policy-rc.d /rootfs/var/log/unifi_package.log && \
    rm -f /rootfs/etc/systemd/system/multi-user.target.wants/unifi-innerspace.service

# 4. Copy custom entrypoint and diagnostics tools
COPY rootfs/ /rootfs/
RUN chmod 755 /rootfs/run.sh /rootfs/usr/local/bin/uos-diagnostics /rootfs/usr/local/bin/systemd-dbus-shim.py /rootfs/usr/local/bin/uos-supervisor-shim.mjs

# --- Stage 2: Final Runtime Image ---
FROM scratch
LABEL org.opencontainers.image.authors="HomeAssistant-Apps Contributors"
LABEL org.opencontainers.image.title="UniFi OS - Early Access"
LABEL org.opencontainers.image.description="Self-hosted UniFi OS Server 6+ & UniFi Network controller for Home Assistant OS"
LABEL org.opencontainers.image.source="https://github.com/matthijsberg/HomeAssistant-Apps"

ENV UOS_SERVER_VERSION="6.0.24" \
    UNIFI_NETWORK_VERSION="11.1.61-38169-1" \
    UNIFI_INNERSPACE_VERSION="1.4.3" \
    UNIFI_MATTER_VERSION="1.0.3" \
    APP_VERSION="6.0.24" \
    APP_MODEL="UOSSERVER" \
    PRODUCT_NAME="UniFi OS Server" \
    DEBIAN_FRONTEND="noninteractive"

COPY --from=extractor /rootfs /

EXPOSE 443/tcp 80/tcp 8080/tcp 8443/tcp 8444/tcp 8880/tcp 6789/tcp 3478/udp 10003/udp 10001/udp 5514/udp

ENTRYPOINT ["/run.sh"]
