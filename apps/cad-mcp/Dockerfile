FROM python:3.12-slim-bookworm

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    PATH="/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Headless VTK/OpenCascade offscreen rendering dependencies (no VNC/desktop).
# Force IPv4 and fail loudly on apt index fetch errors so silent warnings never break builds.
RUN printf 'Acquire::ForceIPv4 "true";\nAcquire::http::Timeout "15";\nAcquire::Retries "3";\n' \
        > /etc/apt/apt.conf.d/99network \
    && apt-get update -o APT::Update::Error-Mode=any \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        xvfb \
        xauth \
        libgl1 \
        libgl1-mesa-dri \
        libegl1 \
        libglu1-mesa \
        libsm6 \
        libxext6 \
        libxrender1 \
        libxcursor1 \
        libxft2 \
        libxinerama1 \
        libgomp1 \
        fontconfig \
        fonts-dejavu-core \
        jq \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv

WORKDIR /opt/cad-mcp
COPY requirements.txt .
RUN /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml run.sh ./
COPY src/ ./src/

RUN /opt/venv/bin/pip install --no-cache-dir --no-deps -e . \
    && SITE_PACKAGES="$(/opt/venv/bin/python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" \
    && cp /opt/cad-mcp/src/cad_mcp_app/sitecustomize_hook.py "${SITE_PACKAGES}/sitecustomize.py" \
    && chmod 0755 /opt/cad-mcp/run.sh \
    && mkdir -p /data /share/cad /share/kicad

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=25s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health >/dev/null || exit 1

ENTRYPOINT ["/opt/cad-mcp/run.sh"]
