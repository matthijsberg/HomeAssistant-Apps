worker_processes 1;
pid /var/run/nginx.pid;
error_log stderr warn;

events {
    worker_connections 256;
}

http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    keepalive_timeout 65;
    client_body_buffer_size 16m;
    client_max_body_size 0;

    server_tokens off;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-XSS-Protection "1; mode=block" always;
    add_header Referrer-Policy "no-referrer" always;

    log_format minimal '$remote_addr - $request_uri $status';
    %%ACCESS_LOG%%

    # Dashboard tokens can exceed nginx's default 64-byte map bucket. This must
    # be set before any map block is parsed.
    map_hash_bucket_size 128;

    # Dashboard /api/ carries both normal HTTP requests and WebSocket upgrades
    # (/api/pty, /api/ws, /api/events). Preserve Upgrade semantics without
    # forcing Connection: upgrade onto ordinary REST calls.
    map $http_upgrade $connection_upgrade {
        default upgrade;
        '' close;
    }

%%UPSTREAMS%%
%%DASHBOARD_MAPS%%
%%INGRESS_ACCESS_MAPS%%

    # ── Ingress (HA sidebar — landing page) ──────────────────────────
    server {
        listen %%INGRESS_PORT%%;
        server_name _;

        # Ingress injects the dashboard token and serves a root terminal without
        # its own auth, so only the Supervisor ingress proxy may connect. Other
        # containers on the hassio network get 403.
        allow 172.30.32.2;
        deny all;

        location = / {
            root /var/www;
            try_files /landing.html =404;
            add_header Cache-Control "no-cache";
        }

%%INGRESS_PROFILE_LOCATIONS%%

        # CA certificate download
        location = /cert/ca.crt {
            alias %%CERTS_DIR%%/ca.crt;
            default_type application/x-x509-ca-cert;
            add_header Content-Disposition 'attachment; filename="hermes-agent-ca.crt"';
        }

        # Supervisor watchdog probe; reveals nothing.
        location = /health {
            allow all;
            access_log off;
            return 200 "OK\n";
            add_header Content-Type text/plain;
        }

        location = /ingress/user {
            access_log off;
            default_type application/json;
            return 200 '{"user":"$http_x_ingress_user","remote_user":"$http_x_remote_user_name","hass_user":"$http_x_hass_user_name","role":"$hermes_ingress_role","profile":"$hermes_ingress_profile"}';
        }
    }

    %%INCLUDE_PORTS%%
}
