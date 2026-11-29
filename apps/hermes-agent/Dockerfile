ARG BUILD_FROM
FROM ${BUILD_FROM}

# ── System packages ──────────────────────────────────────────────────
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
        # Prerequisites
        git nginx rsync tmux xz-utils \
        # System packages
        ripgrep ffmpeg \
        # Dependencies
        build-essential python3-dev libffi-dev \
        # Chromium (Browser Automation)
        chromium \
        # SQLite with FTS5 (Memory)
        sqlite3 libsqlite3-dev \
        # MQTT discovery for HA status sensors (system python, not the Hermes venv)
        python3-paho-mqtt \
        # Homebrew deps
        file \
        # Python deps
        python3-pip python3-venv python3-yaml \
        # Important Extras
        iputils-ping less netcat-openbsd \
        # Standard Extras
        bash-completion command-not-found nano openssh-client wget \
        # POSIX ACLs (coding-agent workspace access)
        acl \
        # Optional Extras
        bat bc dnsutils fd-find ghostscript htop imagemagick moreutils tree unzip vim yq zip \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/batcat /usr/local/bin/bat \
    && git config --system http.version HTTP/1.1

ENV LANG=C.UTF-8 \
    PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium

# ── Pinned toolchain versions ───────────────────────────────────────
# uv and Node follow Hermes' own pm/lock.json (NousResearch/hermes-agent
# main, 2026-10-23); agent-browser follows the lock of the Hermes revision the
# add-on runs (upstream has since retired it in favour of managed Chromium).
# Go, ttyd and the Homebrew installer are not pinned by Hermes and use their
# latest release. Bump deliberately, together with the checksums.
ARG NODE_VERSION=26.12.1
ARG NODE_SHA256_AMD64=6170b2d474e1c626f43cff3adc118df9fe3b573258a4fc3d850c8dbc6b079bbd
ARG NODE_SHA256_ARM64=42aa04922591ee5d4dbc7740d452621acf28508239daa512f5ee8c47ee224fdb
ARG AGENT_BROWSER_VERSION=0.26.0
ARG GO_VERSION=1.27.3
ARG GO_SHA256_AMD64=65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40
ARG GO_SHA256_ARM64=a06e99309dbcbdca1a8ccd2282c3ee146e55930886e26b4f1193269587165f49
ARG HOMEBREW_INSTALL_COMMIT=8c82c081753d4263da0cfe615ef8d9433425f22b
ARG HOMEBREW_INSTALL_SHA256=5f333bbe53bc490e51e7ccb1df8779b3dd6ee73a1a7379efda216edb08ccb148

# ── uv (Astral) ─────────────────────────────────────────────────────
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy

# ── Node.js (official tarball, checksum-verified) ──────────────────
RUN case "$(dpkg --print-architecture)" in \
        amd64) node_arch=x64;   sha="$NODE_SHA256_AMD64" ;; \
        arm64) node_arch=arm64; sha="$NODE_SHA256_ARM64" ;; \
        *) echo "unsupported arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${node_arch}.tar.xz" -o /tmp/node.tar.xz \
    && echo "${sha}  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -C /usr --strip-components=1 -xJf /tmp/node.tar.xz \
        --exclude=CHANGELOG.md --exclude=LICENSE --exclude=README.md \
    && rm /tmp/node.tar.xz \
    && node --version \
    && npm install -g "agent-browser@${AGENT_BROWSER_VERSION}"

# ── GitHub CLI ───────────────────────────────────────────────────────
RUN curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

# ── Go (checksum-verified) ──────────────────────────────────────────
RUN ARCH=$(dpkg --print-architecture) \
    && case "$ARCH" in amd64) sha="$GO_SHA256_AMD64" ;; arm64) sha="$GO_SHA256_ARM64" ;; esac \
    && curl -fsSL "https://go.dev/dl/go${GO_VERSION}.linux-${ARCH}.tar.gz" -o /tmp/go.tar.gz \
    && echo "${sha}  /tmp/go.tar.gz" | sha256sum -c - \
    && tar -C /usr/local -xzf /tmp/go.tar.gz \
    && rm /tmp/go.tar.gz
ENV PATH="/usr/local/go/bin:${PATH}"

# ── ttyd (compiled from source for glibc forkpty) ────────────────────
ARG TTYD_VERSION=1.7.7
RUN apt-get update && apt-get install -y --no-install-recommends \
        cmake libjson-c-dev libwebsockets-dev \
    && git -c http.version=HTTP/1.1 clone --branch "$TTYD_VERSION" --depth 1 \
        https://github.com/tsl0922/ttyd.git /tmp/ttyd \
    && cd /tmp/ttyd && mkdir build && cd build \
    && cmake .. -DCMAKE_BUILD_TYPE=Release \
    && make -j"$(nproc)" && make install \
    && rm -rf /tmp/ttyd \
    && apt-get purge -y cmake \
    && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
    && ttyd --version

# ── Homebrew (Linuxbrew) ────────────────────────────────────────────
RUN useradd -r -m -s /bin/bash -d /home/linuxbrew linuxbrew \
    && mkdir -p /opt/linuxbrew \
    && chown -R linuxbrew:linuxbrew /opt/linuxbrew
RUN curl -fsSL "https://raw.githubusercontent.com/Homebrew/install/${HOMEBREW_INSTALL_COMMIT}/install.sh" \
        -o /tmp/brew-install.sh \
    && echo "${HOMEBREW_INSTALL_SHA256}  /tmp/brew-install.sh" | sha256sum -c - \
    && chmod 0755 /tmp/brew-install.sh \
    && su - linuxbrew -c 'NONINTERACTIVE=1 /bin/bash /tmp/brew-install.sh' \
    && rm /tmp/brew-install.sh \
    && /home/linuxbrew/.linuxbrew/bin/brew --version

# ── Coding-agent user ───────────────────────────────────────────────
# Unprivileged account for Claude Code / Antigravity (see coding-agents.sh).
RUN useradd -r -M -s /bin/bash -d /config/.coding-agents coder

# ── Addon files ──────────────────────────────────────────────────────
COPY run.sh /
COPY nginx-render.sh /
COPY profile-init.sh /
COPY ha-user-sync.sh /
COPY tls-certs.sh /
COPY backup-setup.sh /
COPY desktop-backend.sh /
COPY ha_mcp_config.py /
COPY ha_platform_config.py /
COPY ha_sensor_reporter.py /
COPY api-server.sh /usr/local/lib/hermes-api-server.sh
COPY gateway-launcher.py /usr/local/lib/hermes-gateway-launcher.py
COPY gateway-launcher.py /usr/local/lib/hermes-cli/hermes
COPY dashboard-launcher.py /usr/local/lib/hermes-dashboard-launcher.py
COPY ingress-users.py /usr/local/lib/hermes-ingress-users.py
COPY source-channel.py /usr/local/lib/hermes-source-channel.py
COPY gateway-child.sh /usr/local/lib/hermes-gateway-child.sh
COPY gateway-supervisor.py /usr/local/lib/hermes-gateway-supervisor.py
COPY gateway-logger.py /usr/local/lib/hermes-gateway-logger.py
COPY nginx-render.sh /usr/local/lib/hermes-nginx-render.sh
COPY profile-init.sh /usr/local/lib/hermes-profile-init.sh
COPY ha-user-sync.sh /usr/local/lib/hermes-ha-user-sync.sh
COPY tls-certs.sh /usr/local/lib/hermes-tls-certs.sh
COPY backup-setup.sh /usr/local/lib/hermes-backup-setup.sh
COPY hermes-wrapper.sh.tpl /usr/local/lib/hermes-wrapper.sh.tpl
COPY desktop-backend.sh /usr/local/lib/hermes-desktop-backend.sh
COPY coding-agents.sh /usr/local/lib/hermes-coding-agents.sh
COPY coding-agent-wrapper.sh /usr/local/lib/hermes-coding-agent-wrapper
COPY desktop-backend-launcher.py /usr/local/bin/hermes-desktop-backend
COPY nginx.conf.tpl /etc/nginx/nginx.conf.tpl
COPY nginx-ports.conf.tpl /etc/nginx/nginx-ports.conf.tpl
COPY landing.html.tpl /var/www/landing.html.tpl
COPY loading.html /var/www/loading.html
COPY brew-wrapper.sh /usr/local/bin/brew-wrapper
COPY dashboard-patches.py /usr/local/bin/hermes-dashboard-patches
COPY ha_mcp_config.py /usr/local/bin/hermes-ha-mcp-config
COPY ha_platform_config.py /usr/local/bin/hermes-ha-platform-config
COPY ha_sensor_reporter.py /usr/local/bin/hermes-ha-sensor-reporter
RUN chmod 0755 /usr/local/lib/hermes-coding-agent-wrapper \
    && ln -s /usr/local/lib/hermes-coding-agent-wrapper /usr/local/bin/claude \
    && ln -s /usr/local/lib/hermes-coding-agent-wrapper /usr/local/bin/agy
RUN chmod +x /run.sh /usr/local/bin/brew-wrapper /usr/local/bin/hermes-dashboard-patches /usr/local/bin/hermes-desktop-backend /usr/local/bin/hermes-ha-mcp-config /usr/local/bin/hermes-ha-platform-config /usr/local/bin/hermes-ha-sensor-reporter /usr/local/lib/hermes-gateway-child.sh

# ── nginx dirs ───────────────────────────────────────────────────────
RUN mkdir -p /var/www /var/log/nginx /run/nginx

# Runtime HOME (build uses /root, runtime uses /config = addon persistent storage)
ENV HOME=/config

# Add-on version for logs and sensors. Supervisor passes BUILD_VERSION from
# config.yaml; the copied manifest is the fallback for other builders.
COPY config.yaml /usr/local/lib/hermes-addon-config.yaml
ARG BUILD_VERSION
ENV ADDON_VERSION=${BUILD_VERSION}

CMD ["/run.sh"]
