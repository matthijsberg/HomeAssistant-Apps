FROM python:3.12-slim-bookworm

ARG SEARXNG_COMMIT=24d2ed53d4df3d2693700beae5c2db3a610e67e3

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SEARXNG_SETTINGS_PATH="/etc/searxng/settings.yml" \
    PATH="/opt/gateway-venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Force IPv4 for apt to avoid HAOS container IPv6 stalls; install minimal runtime deps
RUN printf 'Acquire::ForceIPv4 "true";\nAcquire::http::Timeout "15";\nAcquire::Retries "3";\n' \
        > /etc/apt/apt.conf.d/99network \
    && apt-get update -o APT::Update::Error-Mode=any \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        curl \
        libxml2 \
        libxslt1.1 \
        tar \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged service user
RUN groupadd --gid 977 searxng \
    && useradd --uid 977 --gid 977 --home-dir /opt/searxng --shell /usr/sbin/nologin --create-home searxng

# Fetch pinned SearXNG release tarball and install into isolated /opt/searxng-venv
RUN mkdir -p /opt/searxng /etc/searxng /var/cache/searxng /data \
    && curl -fsSL "https://github.com/searxng/searxng/archive/${SEARXNG_COMMIT}.tar.gz" \
        | tar -xz --strip-components=1 -C /opt/searxng \
    && printf 'VERSION_STRING = "2026.12.12+24d2ed53d"\nVERSION_TAG = "2026.12.12+24d2ed53d"\nDOCKER_TAG = "2026.12.12-24d2ed53d"\nGIT_URL = "https://github.com/searxng/searxng"\nGIT_BRANCH = "master"\n' \
        > /opt/searxng/searx/version_frozen.py \
    && python3 -m venv /opt/searxng-venv \
    && /opt/searxng-venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/searxng-venv/bin/pip install --no-cache-dir \
        -r /opt/searxng/requirements.txt \
        -r /opt/searxng/requirements-server.txt \
    && rm -rf /opt/searxng/tests /opt/searxng/docs /opt/searxng/.github

# Install FastAPI + Trafilatura + PyPDF gateway in its own isolated venv
WORKDIR /opt/searxng-web
COPY requirements.txt .
RUN python3 -m venv /opt/gateway-venv \
    && /opt/gateway-venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/gateway-venv/bin/pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml run.sh ./
COPY src/ ./src/

RUN /opt/gateway-venv/bin/pip install --no-cache-dir --no-deps -e . \
    && chmod 0755 /opt/searxng-web/run.sh \
    && chown -R searxng:searxng /opt/searxng /etc/searxng /var/cache/searxng /opt/searxng-web /data

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=25s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/health >/dev/null || exit 1

ENTRYPOINT ["/opt/searxng-web/run.sh"]
