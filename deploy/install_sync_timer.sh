#!/bin/bash
# Turn on the nightly sync, then remove the crontab line that it replaces.
#
# Called as root by setup_admin_service.sh. Safe to run again. Only that exact
# line is removed, and only once the timer is on.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# The override exists for tests/sync_timer_test.py.
UNIT_DIR="${SYNC_TIMER_UNIT_DIR:-/etc/systemd/system}"
TIMER="aatf-git-sync.timer"
OLD_LINE='0 4 * * * cd /home/ubuntu/ai-news-aggregator && git pull origin main >> git-pull.log 2>&1'

install -m 0644 "$HERE/units/$TIMER" "$UNIT_DIR/$TIMER"
systemctl daemon-reload
systemctl enable --now "$TIMER"
systemctl is-enabled --quiet "$TIMER"
systemctl is-active --quiet "$TIMER"

# Fails when ubuntu has no crontab, and then there is nothing to remove.
table="$(crontab -u ubuntu -l 2>/dev/null)" || table=""
if grep -Fxq -- "$OLD_LINE" <<<"$table"; then
    # grep ends with 1 when no line is left, and with 2 when it failed.
    table="$(grep -Fxv -- "$OLD_LINE" <<<"$table" || [ "$?" -eq 1 ])"
    printf '%s\n' "$table" | crontab -u ubuntu -
    echo "Removed the nightly git pull from ubuntu's crontab. $TIMER does it now."
fi
if grep -F "git pull" <<<"$table"; then
    echo "NOTE: the line above is still in ubuntu's crontab. Remove it by hand if $TIMER replaces it too."
fi
