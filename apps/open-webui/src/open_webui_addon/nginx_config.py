"""Nginx configuration renderer for direct HTTPS/PWA access to Open WebUI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from open_webui_addon.config import AddonConfig, load_config


def render_nginx_config(
    config: AddonConfig,
    *,
    listen_port: int = 8788,
    upstream_port: int = 8081,
    ssl_dir: Path = Path("/ssl"),
    verify_ssl_files: bool = True,
) -> str:
    """Render an Nginx configuration proxying HTTPS (or HTTP) to Open WebUI."""
    if config.ssl:
        cert_path = ssl_dir / config.certfile
        key_path = ssl_dir / config.keyfile
        if verify_ssl_files:
            if not cert_path.is_file():
                raise FileNotFoundError(
                    f"SSL certificate not found at {cert_path}. "
                    "Verify /ssl mapping and certfile option, or disable ssl."
                )
            if not key_path.is_file():
                raise FileNotFoundError(
                    f"SSL private key not found at {key_path}. "
                    "Verify /ssl mapping and keyfile option, or disable ssl."
                )
        listen_block = f"""        listen {listen_port} ssl;
        http2 on;
        ssl_certificate {cert_path};
        ssl_certificate_key {key_path};
        ssl_protocols TLSv1.2 TLSv1.3;
        ssl_ciphers HIGH:!aNULL:!MD5;
        ssl_prefer_server_ciphers on;
        ssl_session_cache shared:SSL:10m;
        ssl_session_timeout 10m;"""
        forwarded_proto = "https"
    else:
        listen_block = f"        listen {listen_port};"
        forwarded_proto = "$scheme"

    return f"""worker_processes auto;
pid /run/nginx/nginx.pid;
error_log /dev/stderr warn;

events {{
    worker_connections 512;
}}

http {{
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    tcp_nopush on;
    keepalive_timeout 65;
    server_tokens off;
    access_log off;

    client_max_body_size 100m;
    client_body_buffer_size 16m;

    map $http_upgrade $connection_upgrade {{
        default upgrade;
        '' '';
    }}

    upstream open_webui_backend {{
        server 127.0.0.1:{upstream_port};
        keepalive 32;
    }}

    server {{
{listen_block}
        server_name _;

        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;

        location / {{
            proxy_pass http://open_webui_backend;
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto {forwarded_proto};
            proxy_set_header X-Forwarded-Host $http_host;
            proxy_buffering off;
            proxy_request_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }}
    }}
}}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render Nginx config for Open WebUI HA App")
    parser.add_argument("--options", default="/data/options.json")
    parser.add_argument("--output", default="/etc/nginx/nginx.conf")
    parser.add_argument("--listen-port", type=int, default=8788)
    parser.add_argument("--upstream-port", type=int, default=8081)
    parser.add_argument("--ssl-dir", default="/ssl")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.options)
        rendered = render_nginx_config(
            cfg,
            listen_port=args.listen_port,
            upstream_port=args.upstream_port,
            ssl_dir=Path(args.ssl_dir),
            verify_ssl_files=True,
        )
        Path(args.output).write_text(rendered, encoding="utf-8")
        return 0
    except Exception as exc:
        print(f"[open-webui-addon] ERROR rendering nginx config: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
