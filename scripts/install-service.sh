#!/bin/bash
# Author: DawsonLin
# Email: lin_dongsen@126.com
# Created: 2026-11-26
# Purpose: Install the failover coordinator unit for one role on this host.
#
# The bridge unit is deliberately NOT enabled at boot. The failover component
# decides which host runs the bridge, so an enabled bridge would poll before any
# permission decision was made.
#
# Usage: install-service.sh primary|secondary

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROLE="${1:-}"

function log() {
    echo "[failover-install] $*"
}

function error_quit() {
    echo "[failover-install] ERROR: $*" >&2
    exit 1
}

if [[ "${ROLE}" != "primary" && "${ROLE}" != "secondary" ]]; then
    error_quit "usage: $0 primary|secondary"
fi

command -v systemctl >/dev/null 2>&1 || error_quit "systemd is not available"

UV_BIN="$(command -v uv || true)"
if [[ -z "${UV_BIN}" ]]; then
    error_quit "uv is not on PATH; install it before the unit can start"
fi

CONFIG_FILE="${PROJECT_DIR}/config/failover.env"
if [[ ! -f "${CONFIG_FILE}" ]]; then
    error_quit "missing ${CONFIG_FILE}; copy config/failover.env.example and set the secret"
fi

# The secret must be present before the unit starts. An empty secret would let
# any host forge a heartbeat and silence the secondary, so this is a hard stop
# rather than a warning.
if ! grep -qE '^TOPSAILAI_WEIXIN_FAILOVER_SECRET=.+' "${CONFIG_FILE}"; then
    error_quit "${CONFIG_FILE} does not set TOPSAILAI_WEIXIN_FAILOVER_SECRET"
fi

UNIT_NAME="weixin-failover-${ROLE}.service"
TEMPLATE="${PROJECT_DIR}/deploy/${UNIT_NAME}"
TARGET="/etc/systemd/system/${UNIT_NAME}"

[[ -f "${TEMPLATE}" ]] || error_quit "missing unit template ${TEMPLATE}"

log "installing ${UNIT_NAME}"
sed -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" \
    -e "s|__CONFIG_FILE__|${CONFIG_FILE}|g" \
    -e "s|__UV__|${UV_BIN}|g" \
    "${TEMPLATE}" > "${TARGET}"
chmod 0644 "${TARGET}"

systemctl daemon-reload
systemctl enable "${UNIT_NAME}"
log "enabled ${UNIT_NAME}"

# The bridge must not be enabled at boot on either host. Disabling it here keeps
# the ownership rule true even on a host where it was enabled earlier.
BRIDGE_UNIT="topsailai-weixin.service"
if systemctl is-enabled --quiet "${BRIDGE_UNIT}" 2>/dev/null; then
    log "disabling ${BRIDGE_UNIT}: boot-time ownership belongs to the failover component"
    systemctl disable "${BRIDGE_UNIT}"
fi

log "done; start with: systemctl start ${UNIT_NAME}"
