"""Tests for Nginx TLS/HTTP proxy configuration rendering."""

from __future__ import annotations

from pathlib import Path

import pytest

from open_webui_addon.config import AddonConfig
from open_webui_addon.nginx_config import render_nginx_config


def test_render_nginx_https_with_valid_certs(tmp_path: Path) -> None:
    (tmp_path / "fullchain.pem").write_text("CERT", encoding="utf-8")
    (tmp_path / "privkey.pem").write_text("KEY", encoding="utf-8")
    cfg = AddonConfig(ssl=True, certfile="fullchain.pem", keyfile="privkey.pem")
    rendered = render_nginx_config(cfg, listen_port=8788, upstream_port=8081, ssl_dir=tmp_path)
    assert "listen 8788 ssl;" in rendered
    assert "http2 on;" in rendered
    assert "Strict-Transport-Security" not in rendered
    assert "'' '';" in rendered
    assert f"ssl_certificate {tmp_path / 'fullchain.pem'};" in rendered
    assert f"ssl_certificate_key {tmp_path / 'privkey.pem'};" in rendered
    assert "proxy_buffering off;" in rendered
    assert "proxy_set_header Upgrade $http_upgrade;" in rendered
    assert "server 127.0.0.1:8081;" in rendered


def test_render_nginx_fails_closed_when_cert_missing(tmp_path: Path) -> None:
    cfg = AddonConfig(ssl=True, certfile="fullchain.pem", keyfile="privkey.pem")
    with pytest.raises(FileNotFoundError):
        render_nginx_config(cfg, ssl_dir=tmp_path, verify_ssl_files=True)


def test_render_nginx_plain_http_mode(tmp_path: Path) -> None:
    cfg = AddonConfig(ssl=False)
    rendered = render_nginx_config(cfg, listen_port=8788, upstream_port=8081, ssl_dir=tmp_path)
    assert "listen 8788;" in rendered
    assert "ssl_certificate" not in rendered
