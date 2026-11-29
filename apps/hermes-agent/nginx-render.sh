#!/bin/bash
# shellcheck shell=bash
# ─────────────────────────────────────────────────────────────────────
# Nginx config rendering library (sourced by run.sh and by tests).
#
# Consumes these arrays + scalars from the caller:
#   PROFILE_DIRS[]          PROFILE_NAMES[]          PROFILE_PATH_PREFIX[]
#   TTYD_HERMES_PORTS[]     TTYD_TERMINAL_PORTS[]    API_PORTS[]
#   DASHBOARD_PORTS[]       DASHBOARD_TOKENS[]       DASHBOARD_PROXY_SECRET
#   INGRESS_USER_ROWS[]     ("<ha user id> <admin 0|1> <profile|->")
#   ENABLE_TERMINAL         ENABLE_API               ENABLE_DASHBOARD
#   DASHBOARD_AVAILABLE
#
# Nothing here mutates global state. Safe to source repeatedly.
# ─────────────────────────────────────────────────────────────────────

# ttyd serves root shells without its own auth, so it listens on unix sockets
# in a directory only root and the nginx workers (group nogroup) can enter,
# not on 127.0.0.1 where any local user (e.g. the coding-agent user) could
# connect.
TTYD_SOCKET_DIR="${TTYD_SOCKET_DIR:-/run/hermes-ttyd}"

ttyd_socket() {
    printf '%s/%s-%s.sock' "$TTYD_SOCKET_DIR" "$1" "$2"
}

emit_upstreams() {
    local i
    for i in "${!PROFILE_DIRS[@]}"; do
        printf '    upstream ttyd_hermes_%d      { server unix:%s; }\n' "$i" "$(ttyd_socket hermes "$i")"
        printf '    upstream ttyd_terminal_%d    { server unix:%s; }\n' "$i" "$(ttyd_socket terminal "$i")"
        printf '    upstream hermes_api_%d       { server 127.0.0.1:%d; }\n' "$i" "${API_PORTS[$i]}"
        printf '    upstream hermes_dashboard_%d { server 127.0.0.1:%d; }\n' "$i" "${DASHBOARD_PORTS[$i]}"
    done
}

emit_dashboard_maps() {
    local i prefix
    for i in "${!PROFILE_DIRS[@]}"; do
        prefix="${PROFILE_PATH_PREFIX[$i]}"
        cat <<MAP
    map \$http_x_forwarded_prefix \$dashboard_proxy_prefix_${i} {
        default "\$http_x_forwarded_prefix${prefix}/dashboard";
        "" "${prefix}/dashboard";
    }
    map \$http_x_ingress_path \$dashboard_forwarded_prefix_${i} {
        default "\$http_x_ingress_path${prefix}/dashboard";
        "" \$dashboard_proxy_prefix_${i};
    }
MAP
    done
}

# Ingress access (since 2.8.0). Only the Supervisor reaches the ingress server,
# so its X-Remote-User-Id header identifies the Home Assistant user:
#   admin → every profile, terminals, full dashboard
#   user  → own profile's dashboard only, with a reduced API (dashboard-launcher.py)
#   none  → nothing (no profile, or Home Assistant could not be asked yet)
emit_ingress_access_maps() {
    local row id admin profile i
    printf '    map $http_x_remote_user_id $hermes_ingress_role {\n        default none;\n'
    for row in "${INGRESS_USER_ROWS[@]}"; do
        read -r id admin profile <<<"$row"
        if [ "$admin" = 1 ]; then
            printf '        "%s" admin;\n' "$id"
        elif [ "$profile" != "-" ]; then
            printf '        "%s" user;\n' "$id"
        fi
    done
    printf '    }\n'
    printf '    map $http_x_remote_user_id $hermes_ingress_profile {\n        default "";\n'
    for row in "${INGRESS_USER_ROWS[@]}"; do
        read -r id admin profile <<<"$row"
        [ "$profile" != "-" ] && printf '        "%s" "%s";\n' "$id" "$profile"
    done
    printf '    }\n'
    for i in "${!PROFILE_DIRS[@]}"; do
        printf '    map $http_x_remote_user_id $hermes_ingress_allow_%d {\n        default 0;\n' "$i"
        for row in "${INGRESS_USER_ROWS[@]}"; do
            read -r id admin profile <<<"$row"
            if [ "$admin" = 1 ] || [ "$profile" = "${PROFILE_NAMES[$i]}" ]; then
                printf '        "%s" 1;\n' "$id"
            fi
        done
        printf '    }\n'
    done
}

emit_token_maps() {
    local i token
    [ "${DASHBOARD_AVAILABLE:-true}" = "true" ] || return 0
    for i in "${!PROFILE_DIRS[@]}"; do
        token="${DASHBOARD_TOKENS[$i]}"
        cat <<TOK
    map "\$http_x_hermes_session_token|\$http_authorization|\$arg_token" \$dashboard_token_ok_${i} {
        default 0;
        ~^${token}\| 1;
        ~^\|Bearer\ ${token}\| 1;
        ~\|${token}\$ 1;
    }
TOK
    done
}

_emit_blocks_for_prefix() {
    local server_kind="$1" i="$2" prefix="$3" token="$4"
    local show_terminal="$5" show_api="$6" show_dashboard="$7"
    local auth_off="$8" proto_header="$9"

    if [ -n "$prefix" ]; then
        cat <<PROFRED

        # ── Profile ${i} (${PROFILE_NAMES[$i]}): root redirect ──
        location = ${prefix} { ${auth_off} return 302 ${prefix}/hermes/; }
        location = ${prefix}/ { ${auth_off} return 302 ${prefix}/hermes/; }
PROFRED
    fi

    if [ "$show_terminal" = "true" ]; then
        local terminal_guard=""
        if [ "$server_kind" = "ingress" ]; then
            terminal_guard="if (\$hermes_ingress_role != admin) { return 403 'The terminal is only available to Home Assistant administrators.\n'; }"
        elif [ -z "${ACCESS_PASSWORD:-}" ]; then
            terminal_guard="return 403 'Direct terminal access requires access_password to be configured in App options.\n';"
        fi

        cat <<HLOC

        # ── Profile ${i} (${PROFILE_NAMES[$i]}): hermes + terminal ──
        location = ${prefix}/hermes { return 302 ${prefix}/hermes/; }
        location ${prefix}/hermes/ {
            ${terminal_guard}
            proxy_pass http://ttyd_hermes_${i};
            proxy_http_version 1.1;
            proxy_set_header Upgrade \$http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host \$host;
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }

        location = ${prefix}/terminal { return 302 ${prefix}/terminal/; }
        location ${prefix}/terminal/ {
            ${terminal_guard}
            proxy_pass http://ttyd_terminal_${i};
            proxy_http_version 1.1;
            proxy_set_header Upgrade \$http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host \$host;
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }
HLOC
    fi

    if [ "$show_api" = "true" ]; then
        cat <<ALOC

        # ── Profile ${i} (${PROFILE_NAMES[$i]}): API ──
        location ${prefix}/v1/ {
            ${auth_off}
            proxy_pass http://hermes_api_${i}/v1/;
            proxy_http_version 1.1;
            proxy_set_header Host \$host;
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }

        location ${prefix}/api/ {
            ${auth_off}
            proxy_pass http://hermes_api_${i}/api/;
            proxy_http_version 1.1;
            proxy_set_header Host \$host;
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }

        # Detailed readiness (upstream 1.3.5) is outside /v1/ and keeps API
        # Bearer auth. Do not expose the whole /health/ prefix.
        location = ${prefix}/health/detailed {
            ${auth_off}
            proxy_pass http://hermes_api_${i}/health/detailed;
            proxy_http_version 1.1;
            proxy_set_header Authorization \$http_authorization;
            proxy_set_header Host \$host;
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
        }
ALOC
    fi

    if [ "$show_dashboard" = "true" ]; then
        token_guard=""
        local access_guard="" role="admin"
        if [ "$server_kind" != "ingress" ]; then
            token_guard="if (\$dashboard_token_ok_${i} = 0) { return 401; }"
        else
            access_guard="if (\$hermes_ingress_allow_${i} = 0) { return 403 'This profile belongs to another Home Assistant user.\n'; }"
            role="\$hermes_ingress_role"
        fi
        # The dashboard rejects requests without this secret, so local
        # processes cannot reach it (or its token) on 127.0.0.1.
        local proxy_headers="proxy_set_header X-Hermes-Proxy-Secret \"${DASHBOARD_PROXY_SECRET:-}\"; proxy_set_header X-Hermes-Role \"${role}\";"
        cat <<DHEAD

        # ── Profile ${i} (${PROFILE_NAMES[$i]}): dashboard ──
        location = ${prefix}/dashboard { return 302 ${prefix}/dashboard/; }
DHEAD
        if [ "$server_kind" != "ingress" ]; then
            cat <<DSTATUS
        # Public health endpoint — landing-page status indicator calls this
        # unauthenticated. Mirrors Hermes' own _PUBLIC_API_PATHS whitelist.
        location = ${prefix}/dashboard/api/status {
            ${auth_off}
            proxy_pass http://hermes_dashboard_${i}/api/status;
            proxy_http_version 1.1;
            ${proxy_headers}
            proxy_set_header Host 127.0.0.1;
            proxy_set_header X-Forwarded-Host \$host;
            proxy_set_header X-Forwarded-Prefix \$dashboard_forwarded_prefix_${i};
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_set_header Authorization "Bearer ${token}";
            proxy_buffering off;
        }
DSTATUS
        fi
        cat <<DAPI
        location ${prefix}/dashboard/api/ {
            ${auth_off}
            ${token_guard}
            ${access_guard}
            proxy_pass http://hermes_dashboard_${i}/api/;
            proxy_http_version 1.1;
            ${proxy_headers}
            proxy_set_header Upgrade \$http_upgrade;
            proxy_set_header Connection \$connection_upgrade;
            proxy_set_header Origin "http://127.0.0.1";
            proxy_set_header Host 127.0.0.1;
            proxy_set_header X-Forwarded-Host \$host;
            proxy_set_header X-Forwarded-Prefix \$dashboard_forwarded_prefix_${i};
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_set_header Authorization "Bearer ${token}";
            proxy_buffering off;
            proxy_read_timeout 300s;
            proxy_send_timeout 300s;
        }

        location ${prefix}/dashboard/ {
            ${access_guard}
            proxy_pass http://hermes_dashboard_${i}/;
            proxy_http_version 1.1;
            ${proxy_headers}
            proxy_set_header Host 127.0.0.1;
            proxy_set_header X-Forwarded-Host \$host;
            proxy_set_header X-Forwarded-Prefix \$dashboard_forwarded_prefix_${i};
            proxy_set_header X-Real-IP \$remote_addr;
            ${proto_header}
            proxy_buffering off;
            proxy_read_timeout 300s;
            proxy_send_timeout 300s;
        }
DAPI
    fi
}

# server_kind: ingress | http | https
emit_profile_locations() {
    local server_kind="$1"
    local proto_header=""
    local auth_off=""
    case "$server_kind" in
        https) proto_header='proxy_set_header X-Forwarded-Proto https;' ;;
    esac
    case "$server_kind" in
        http|https) auth_off='%%AUTH_BASIC_OFF%%' ;;
    esac

    local show_terminal="false"
    if [ "$server_kind" = "ingress" ] || [ "$ENABLE_TERMINAL" = "true" ]; then
        show_terminal="true"
    fi
    local show_api="false"
    if [ "$server_kind" = "ingress" ] || [ "$ENABLE_API" = "true" ]; then
        show_api="true"
    fi
    local show_dashboard="false"
    if [ "$DASHBOARD_AVAILABLE" = "true" ]; then
        if [ "$server_kind" = "ingress" ] || [ "$ENABLE_DASHBOARD" = "true" ]; then
            show_dashboard="true"
        fi
    fi

    local i prefix token
    for i in "${!PROFILE_DIRS[@]}"; do
        prefix="${PROFILE_PATH_PREFIX[$i]}"
        token="${DASHBOARD_TOKENS[$i]}"

        _emit_blocks_for_prefix "$server_kind" "$i" "$prefix" "$token" "$show_terminal" "$show_api" "$show_dashboard" "$auth_off" "$proto_header"

        # If primary profile has a named slug (e.g. "alice"), also emit /profile/<name> location aliases
        if [ "$i" -eq 0 ] && [ -n "${PROFILE_NAMES[0]:-}" ] && [ "${PROFILE_NAMES[0]}" != "hermes" ]; then
            _emit_blocks_for_prefix "$server_kind" 0 "/profile/${PROFILE_NAMES[0]}" "$token" "$show_terminal" "$show_api" "$show_dashboard" "$auth_off" "$proto_header"
        fi
    done
}

substitute_marker() {
    local file="$1" marker="$2"
    local insert_file tmp
    insert_file="$(mktemp)"
    cat > "$insert_file"
    tmp="$(mktemp)"
    awk -v marker="$marker" -v inserts="$insert_file" '
        index($0, marker) {
            while ((getline line < inserts) > 0) print line
            close(inserts)
            next
        }
        { print }
    ' "$file" > "$tmp"
    mv "$tmp" "$file"
    rm -f "$insert_file"
}
