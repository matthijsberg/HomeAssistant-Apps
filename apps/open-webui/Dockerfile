FROM ghcr.io/open-webui/open-webui:v0.14.3-slim

ENV LANG=C.UTF-8 \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Force IPv4 for apt inside HAOS Docker builds where IPv6 routes may be unreachable
RUN printf 'Acquire::ForceIPv4 "true";\nAcquire::Retries "3";\nAcquire::http::Timeout "30";\n' \
        > /etc/apt/apt.conf.d/99network \
    && apt-get update -o APT::Update::Error-Mode=any \
    && apt-get install -y --no-install-recommends \
        nginx \
        jq \
        curl \
        openssl \
        ca-certificates \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default

# Install lightweight add-on orchestration & HA user sync package
COPY src/open_webui_addon /opt/open-webui-addon/open_webui_addon
COPY run.sh /usr/local/bin/open-webui-addon-run.sh
RUN chmod 755 /usr/local/bin/open-webui-addon-run.sh \
    && mkdir -p /data/open-webui /var/log/nginx /run/nginx \
    && python3 -m compileall -q /opt/open-webui-addon/open_webui_addon

ENV PYTHONPATH="/opt/open-webui-addon"

EXPOSE 8788

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8081/health | jq -ne 'input.status == true' >/dev/null || exit 1

ENTRYPOINT []
CMD ["/usr/local/bin/open-webui-addon-run.sh"]
