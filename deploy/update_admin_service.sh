#!/bin/bash
# Update the admin service from the checkout, or go back to the version before.
#
#   sudo deploy/update_admin_service.sh
#   sudo deploy/update_admin_service.sh --rollback
#
# Every version lives in its own folder with its own virtualenv:
#
#   /opt/aatf-admin/releases/<time>-<random>/   admin_service/ scripts/ venv/
#   /opt/aatf-admin/current                     link to the one that runs
#
# A new version is built there, imported, and started on a spare port with the
# real settings but its own empty state. Only if it answers correctly does the
# service switch to it. Until then nothing the running version uses is touched.
# If it then fails in place, the version before is put back.
#
# Exit: 0 updated | anything else: the earlier version is what runs.
set -euo pipefail
umask 022

# The overrides exist for tests/admin_update_test.py.
REPO_DIR="${ADMIN_UPDATE_REPO_DIR:-/home/ubuntu/ai-news-aggregator}"
APP_DIR="${ADMIN_UPDATE_APP_DIR:-/opt/aatf-admin}"
ENV_FILE="${ADMIN_UPDATE_ENV_FILE:-/etc/aatf-admin/admin.env}"
UNIT_FILE="${ADMIN_UPDATE_UNIT_FILE:-/etc/systemd/system/aatf-admin.service}"
SERVICE_USER="${ADMIN_UPDATE_USER:-aatfadmin}"
PORT="${ADMIN_UPDATE_PORT:-8200}"
CHECK_PORT="${ADMIN_UPDATE_CHECK_PORT:-8201}"
WAIT_SECONDS="${ADMIN_UPDATE_WAIT:-30}"

SERVICE="aatf-admin.service"
CANDIDATE="aatf-admin-candidate.service"
CURRENT="$APP_DIR/current"
RELEASE=""
PHASE="building"

status_of() {
    curl -s -o /dev/null -w '%{http_code}' --noproxy '*' --max-time 5 \
        -H 'X-Requested-With: XMLHttpRequest' "http://127.0.0.1:$1$2" || true
}

# Healthy: it answers, it still refuses a caller without an Access token, and
# the answer came from this unit rather than something else on the port.
wait_until_healthy() {
    local port="$1" unit="$2" deadline=$((SECONDS + WAIT_SECONDS))
    while [ "$SECONDS" -lt "$deadline" ]; do
        if [ "$(status_of "$port" /api/health)" = 200 ] \
            && [ "$(status_of "$port" /api/me)" = 401 ] \
            && systemctl is-active --quiet "$unit"; then
            return 0
        fi
        sleep 1
    done
    return 1
}

point_current_at() {
    ln -s "$1" "$APP_DIR/.current.$$"
    # rename() replaces the link in one step, so it never goes missing.
    python3 -c 'import os, sys; os.replace(*sys.argv[1:])' "$APP_DIR/.current.$$" "$CURRENT"
}

# Put back what release $1 replaced: its unit file, and its folder unless it
# was the first release (before that, the service ran from APP_DIR itself).
restore_what_it_replaced() {
    local replaced
    replaced="$(cat "$1/replaced.release")"
    if [ -n "$replaced" ]; then
        point_current_at "$replaced"
    else
        rm -f "$CURRENT"
    fi
    install -m 0644 "$1/replaced.service" "$UNIT_FILE"
    systemctl daemon-reload
    systemctl restart "$SERVICE"
    wait_until_healthy "$PORT" "$SERVICE"
}

finish() {
    local code=$?
    trap - EXIT
    trap '' TERM INT HUP  # a second signal must not interrupt the way back
    set +e
    systemctl stop "$CANDIDATE" >/dev/null 2>&1
    case "$PHASE" in
        building)
            [ -n "$RELEASE" ] && rm -rf "$RELEASE"
            echo "Update stopped. The version that was running is still running." >&2
            ;;
        switching)
            if [ ! -f "$RELEASE/replaced.service" ]; then
                systemctl stop "$SERVICE"
                rm -rf "$CURRENT" "$UNIT_FILE" "$RELEASE"
                systemctl daemon-reload
                echo "The service did not start, and there is no earlier version. Nothing was installed." >&2
            elif restore_what_it_replaced "$RELEASE"; then
                echo "The new version failed in place. The earlier version is running again." >&2
                rm -rf "$RELEASE"
            else
                echo "The new version failed in place, and so did the earlier one." >&2
                echo "See: journalctl -u $SERVICE" >&2
            fi
            ;;
    esac
    if [ "$PHASE" != "done" ] && [ "$code" -eq 0 ]; then code=1; fi
    exit "$code"
}

build() {
    mkdir -p "$APP_DIR/releases"
    RELEASE="$(mktemp -d "$APP_DIR/releases/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
    chmod 0755 "$RELEASE"

    echo "Building $RELEASE"
    mkdir "$RELEASE/scripts"
    cp -R "$REPO_DIR/admin_service" "$RELEASE/admin_service"
    cp "$REPO_DIR/scripts/source_egress.py" "$RELEASE/scripts/source_egress.py"
    cp "$REPO_DIR/deploy/aatf-admin.service.example" "$RELEASE/aatf-admin.service"
    # For the panel's System screen, which shows it as unknown if this is empty.
    git -c safe.directory="$REPO_DIR" -C "$REPO_DIR" rev-parse HEAD \
        > "$RELEASE/commit" 2>/dev/null || true
    find "$RELEASE" -name __pycache__ -prune -exec rm -rf {} +
    if ! diff -r -q -x __pycache__ "$REPO_DIR/admin_service" "$RELEASE/admin_service" >&2; then
        echo "The checkout changed while it was being copied. Run the update again." >&2
        return 1
    fi

    python3 -m venv "$RELEASE/venv"
    "$RELEASE/venv/bin/pip" install --quiet -r "$RELEASE/admin_service/requirements.txt"
}

check() {
    echo "Checking it on port $CHECK_PORT"
    (cd "$RELEASE" && venv/bin/python -c 'import admin_service.app')

    # Its own state, so that a trial start cannot change the live database or
    # delete a draft.
    local state="$RELEASE/check-state"
    mkdir "$state"
    chown "$SERVICE_USER" "$state"

    systemctl stop "$CANDIDATE" >/dev/null 2>&1 || true
    systemd-run --quiet --collect --unit="$CANDIDATE" --service-type=exec \
        --uid="$SERVICE_USER" --gid="$(id -gn "$SERVICE_USER")" \
        --working-directory="$RELEASE" \
        -p EnvironmentFile="$ENV_FILE" -p UMask=0002 -p PrivateTmp=true \
        -p ProtectSystem=strict -p ProtectHome=read-only -p ReadWritePaths="$state" \
        -- /usr/bin/env ADMIN_STATE_DB="$state/admin.sqlite3" \
        "$RELEASE/venv/bin/uvicorn" --factory admin_service.app:create_app \
        --host 127.0.0.1 --port "$CHECK_PORT" --no-server-header --log-level info
    if ! wait_until_healthy "$CHECK_PORT" "$CANDIDATE"; then
        echo "The new version is not healthy. Its output:" >&2
        journalctl -u "$CANDIDATE" -n 40 --no-pager -o cat >&2 || true
        return 1
    fi
    systemctl stop "$CANDIDATE"
    rm -rf "$state"
}

switch() {
    if [ -f "$UNIT_FILE" ]; then
        cp "$UNIT_FILE" "$RELEASE/replaced.service"
        readlink "$CURRENT" > "$RELEASE/replaced.release" || true
    fi

    echo "Switching to it"
    PHASE="switching"
    point_current_at "$RELEASE"
    install -m 0644 "$RELEASE/aatf-admin.service" "$UNIT_FILE"
    systemctl daemon-reload
    systemctl restart "$SERVICE"
    wait_until_healthy "$PORT" "$SERVICE"
    PHASE="done"
}

remove_old_releases() {
    local keep folder
    keep="$(cat "$RELEASE/replaced.release" 2>/dev/null || true)"
    for folder in "$APP_DIR"/releases/*; do
        if [ "$folder" != "$RELEASE" ] && [ "$folder" != "$keep" ]; then
            rm -rf "$folder"
        fi
    done
}

rollback() {
    local from
    from="$(readlink "$CURRENT" || true)"
    if [ -z "$from" ] || [ ! -f "$from/replaced.service" ]; then
        echo "There is no earlier version to go back to." >&2
        return 1
    fi
    local replaced
    replaced="$(cat "$from/replaced.release")"
    if [ -n "$replaced" ] && [ ! -d "$replaced" ]; then
        echo "The earlier version, $replaced, is no longer kept." >&2
        return 1
    fi
    trap '' TERM INT HUP
    if ! restore_what_it_replaced "$from"; then
        echo "The earlier version is not healthy. Going back to the one that was running." >&2
        point_current_at "$from"
        install -m 0644 "$from/aatf-admin.service" "$UNIT_FILE"
        systemctl daemon-reload
        systemctl restart "$SERVICE"
        wait_until_healthy "$PORT" "$SERVICE" || echo "It is not healthy either. See: journalctl -u $SERVICE" >&2
        return 1
    fi
    echo "Rolled back. The admin service is healthy."
}

main() {
    mkdir -p "$APP_DIR"
    exec 9>"$APP_DIR/.update.lock"
    flock -n 9 || { echo "Another update is running." >&2; exit 1; }
    # A lost connection makes the next echo fail, which ends the update cleanly.
    trap '' PIPE

    if [ "${1:-}" = "--rollback" ]; then
        rollback
        return
    elif [ "$#" -gt 0 ]; then
        echo "usage: update_admin_service.sh [--rollback]" >&2
        return 2
    fi

    trap finish EXIT
    trap 'exit 143' TERM INT HUP
    build
    check
    switch
    remove_old_releases
    echo "Updated. The admin service is healthy."
}

main "$@"
