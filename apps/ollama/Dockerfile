FROM ollama/ollama:0.40.21

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG DEBIAN_FRONTEND=noninteractive
ARG BASHIO_VERSION=v0.20.0
ARG BASHIO_SHA256=af6247350f91753442a28b7f678bf05445b92fd7bd904941cbf7c3246e96d80b
ARG MARKED_VERSION=18.4.0
ARG MARKED_SHA256=ab94b9fb8f0be18b3f0e3e25982653014149e36edde6a16367e327f10e273bdc
ARG DOMPURIFY_VERSION=3.5.1
ARG DOMPURIFY_SHA256=a13be6d8a4a810f42894a3112b219d642e403146100afee22d923a0ae9476d64

# Force IPv4 & bounded retries for reliable HAOS Docker apt builds
RUN printf 'Acquire::ForceIPv4 "true";\nAcquire::Retries "3";\nAcquire::http::Timeout "30";\n' \
    > /etc/apt/apt.conf.d/99network

# Upgrade OS packages and install Mesa Vulkan drivers from PPA
RUN apt-get update -o APT::Update::Error-Mode=any \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gnupg2 \
        pciutils \
        clinfo \
        jq \
        python3 \
        python3-requests \
        software-properties-common \
        gpg-agent \
    && add-apt-repository -y ppa:ernstp/mesarc \
    && apt-get update -o APT::Update::Error-Mode=any \
    && apt-get install -y --no-install-recommends \
        mesa-vulkan-drivers \
        libvulkan1 \
        vulkan-tools \
    && apt-get purge -y --auto-remove software-properties-common gpg-agent \
    && rm -rf /var/lib/apt/lists/*

# Install SHA256-verified Bashio for Home Assistant add-on integration
RUN curl -fsSL -o /tmp/bashio.tar.gz \
        "https://github.com/hassio-addons/bashio/archive/${BASHIO_VERSION}.tar.gz" \
    && echo "${BASHIO_SHA256}  /tmp/bashio.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/bashio \
    && tar zxf /tmp/bashio.tar.gz --strip-components=1 -C /tmp/bashio \
    && mv /tmp/bashio/lib /usr/lib/bashio \
    && ln -sf /usr/lib/bashio/bashio /usr/bin/bashio \
    && rm -rf /tmp/bashio /tmp/bashio.tar.gz

# Vendor SHA256-verified Web UI static assets (air-gapped, no runtime CDN dependency)
RUN mkdir -p /opt/ollama-webui/static \
    && curl -fsSL -o /opt/ollama-webui/static/marked.umd.js \
        "https://cdn.jsdelivr.net/npm/marked@${MARKED_VERSION}/lib/marked.umd.js" \
    && echo "${MARKED_SHA256}  /opt/ollama-webui/static/marked.umd.js" | sha256sum -c - \
    && curl -fsSL -o /opt/ollama-webui/static/purify.min.js \
        "https://cdn.jsdelivr.net/npm/dompurify@${DOMPURIFY_VERSION}/dist/purify.min.js" \
    && echo "${DOMPURIFY_SHA256}  /opt/ollama-webui/static/purify.min.js" | sha256sum -c -

COPY run.sh /run.sh
COPY web_server.py /opt/ollama-webui/web_server.py
COPY index.html /opt/ollama-webui/index.html

RUN chmod 0755 /run.sh \
    && chmod 0644 /opt/ollama-webui/web_server.py /opt/ollama-webui/index.html \
    && chmod 0644 /opt/ollama-webui/static/*.js

ENTRYPOINT ["/run.sh"]
