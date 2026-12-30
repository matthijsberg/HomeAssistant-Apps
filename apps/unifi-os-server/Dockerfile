ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-debian:trixie
FROM ${BUILD_FROM} AS extractor

ARG TARGETARCH
ARG INSTALLER_URL_AMD64="https://fw-download.ubnt.com/data/unifi-os-server/dfa9-linux-x64-6.0.27-e48ba1cc-6d25-52a0-a95b-bc97d6e517cf.27-x64"
ARG INSTALLER_SHA256_AMD64="89838fc8c844469d536412e7a857feb2b3e73057bc5028011331f16135abce1a"
ARG INSTALLER_URL_ARM64="https://fw-download.ubnt.com/data/unifi-os-server/3188-linux-arm64-6.0.27-a34e82ac-72b9-50dd-8838-8573d64865e0.27-arm64"
ARG INSTALLER_SHA256_ARM64="26f08a740c33fc07c1a3dae4320b362945ef39e6aae2576b5caa24cd2fda5460"
ARG MATTER_URL_AMD64="https://fw-download.ubnt.com/data/unifi-matter-controller/f2ac-uos-deb13-amd64-1.0.4-f415847c-6952-54a3-addc-188d5ff87d77.deb"
ARG MATTER_SHA256_AMD64="fd1dec8f0742710d02ade38e2d4a912332304c86923f1f4063540f464fb755a6"
ARG MATTER_URL_ARM64="https://fw-download.ubnt.com/data/unifi-matter-controller/0cca-uos-deb13-arm64-1.0.4-bfcc49fb-42c5-522d-a438-a078e8aafef3.deb"
ARG MATTER_SHA256_ARM64="c284a1ab72170c7bc9e330e06e4a670e8f0c64cd79754affe3e233016f9f9ced"
ARG NETWORK_URL_AMD64="https://fw-download.ubnt.com/data/unifi/10a2-uos-deb13-amd64-11.1.69-38193-1-432f11ed-d05a-5bad-a90f-2a97a792b317.deb"
ARG NETWORK_SHA256_AMD64="5c130a2688675237318ca3395137163c2b2f0887be42f258e9f1d1c0a6508cf3"
ARG NETWORK_URL_ARM64="https://fw-download.ubnt.com/data/unifi/48b6-uos-deb13-arm64-11.1.69-38193-1-6f64ec3a-c0c0-5a0e-93e0-2b1579c64ca2.deb"
ARG NETWORK_SHA256_ARM64="5c130a2688675237318ca3395137163c2b2f0887be42f258e9f1d1c0a6508cf3"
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
    curl -sSL --ipv4 --retry 3 --retry-delay 2 -o installer.bin "${INSTALLER_URL}"; \
    echo "${EXPECTED_SHA256}  installer.bin" | sha256sum -c -

# 2. Extract embedded OCI image and flatten layers into /rootfs
COPY scripts/extract_oci.py /build/extract_oci.py
RUN python3 /build/extract_oci.py && rm -rf /build

# 3. Install docker-systemctl-replacement (systemctl3.py) to manage services without cgroups v2 failure
COPY scripts/patch_systemctl.py /build/patch_systemctl.py
RUN rm -f /rootfs/usr/bin/systemctl /rootfs/sbin/init /rootfs/usr/sbin/init && \
    curl -sSL --ipv4 --retry 3 --retry-delay 2 -o /rootfs/usr/bin/systemctl \
    https://raw.githubusercontent.com/gdraheim/docker-systemctl-replacement/master/files/docker/systemctl3.py && \
    chmod 755 /rootfs/usr/bin/systemctl && \
    python3 /build/patch_systemctl.py && rm -rf /build && \
    if [ -L /rootfs/sbin ]; then ln -sf /usr/bin/systemctl /rootfs/usr/sbin/init; else mkdir -p /rootfs/sbin && ln -sf /usr/bin/systemctl /rootfs/sbin/init; fi

# 3b. Upgrade bundled Temurin 25 JRE (25.0.5.1), UniFi Network (11.1.69) + Matter Controller (1.0.4) and install InnerSpace (1.4.3)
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
    curl -fsSL --ipv4 --retry 3 --retry-delay 2 -o /rootfs/tmp/temurin.deb "${TEMURIN_URL}" && echo "${TEMURIN_SHA}  /rootfs/tmp/temurin.deb" | sha256sum -c - && \
    curl -fsSL --ipv4 --retry 3 --retry-delay 2 -o /rootfs/tmp/matter.deb "${MATTER_URL}" && echo "${MATTER_SHA}  /rootfs/tmp/matter.deb" | sha256sum -c - && \
    curl -fsSL --ipv4 --retry 3 --retry-delay 2 -o /rootfs/tmp/unifi.deb "${NETWORK_URL}" && echo "${NETWORK_SHA}  /rootfs/tmp/unifi.deb" | sha256sum -c - && \
    curl -fsSL --ipv4 --retry 3 --retry-delay 2 -o /rootfs/tmp/innerspace.deb "${INNERSPACE_URL}" && echo "${INNERSPACE_SHA}  /rootfs/tmp/innerspace.deb" | sha256sum -c - && \
    printf '#!/bin/sh\nexit 101\n' > /rootfs/usr/sbin/policy-rc.d && chmod 755 /rootfs/usr/sbin/policy-rc.d && \
    mv /rootfs/etc/dpkg/dpkg.cfg.d/015-ubnt-dpkg-status /rootfs/tmp/015-ubnt-dpkg-status.bak && \
    mv /rootfs/etc/dpkg/dpkg.cfg.d/020-ubnt-dpkg-cache /rootfs/tmp/020-ubnt-dpkg-cache.bak && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs dpkg -i --force-confold /tmp/temurin.deb /tmp/matter.deb /tmp/unifi.deb /tmp/innerspace.deb && \
    cp -L /etc/resolv.conf /rootfs/etc/resolv.conf && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs apt-get -o Acquire::ForceIPv4=true -o APT::Update::Error-Mode=any update && \
    DEBIAN_FRONTEND=noninteractive chroot /rootfs apt-get -o Acquire::ForceIPv4=true install -y --only-upgrade --no-install-recommends \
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

ENV UOS_SERVER_VERSION="6.0.27" \
    UNIFI_NETWORK_VERSION="11.1.69-38193-1" \
    UNIFI_INNERSPACE_VERSION="1.4.3" \
    UNIFI_MATTER_VERSION="1.0.4" \
    APP_VERSION="6.0.27" \
    APP_MODEL="UOSSERVER" \
    PRODUCT_NAME="UniFi OS Server" \
    DEBIAN_FRONTEND="noninteractive"

COPY --from=extractor /rootfs /

EXPOSE 443/tcp 80/tcp 8080/tcp 8443/tcp 8444/tcp 8880/tcp 6789/tcp 3478/udp 10003/udp 10001/udp 5514/udp

ENTRYPOINT ["/run.sh"]
