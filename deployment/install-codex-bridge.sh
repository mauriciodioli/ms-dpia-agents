#!/usr/bin/env bash
# Manual installation script for the Codex Bridge on the AWS host.
#
# This is NOT run by any CI/CD pipeline and is never triggered automatically.
# An administrator runs it manually, once, on the target host (e.g. via SSH),
# reviewing each step before continuing. It provisions a dedicated,
# unprivileged user with its own persistent HOME and the systemd unit; it
# does NOT enable AppArmor changes, copy any personal ChatGPT credentials, or
# start/enable the service for you (final steps are printed at the end for
# the operator to run deliberately).
#
# Usage (as root, from the repository checkout on the host):
#   sudo ./deployment/install-codex-bridge.sh
#
# Optional environment overrides:
#   CODEX_ADMIN_USER   Linux account that already ran `codex login
#                       --device-auth` and has a working `codex` on its PATH
#                       (e.g. installed via nvm). Used ONLY to locate the
#                       already-authenticated `codex` executable so it can be
#                       made reachable for the dedicated service user; no
#                       files or credentials are copied from this account.
#                       Default: the user who invoked sudo ($SUDO_USER).
#   DPIA_REPO_DIR       Path to the ms-dpia-agents checkout on the host.
#                       Default: /opt/dpia-agents
set -euo pipefail

REPO_DIR="${DPIA_REPO_DIR:-/opt/dpia-agents}"
SERVICE_USER=dpia-codex
SERVICE_GROUP=dpia-codex
SERVICE_HOME=/var/lib/dpia-codex
RUNTIME_DIR=/run/dpia-codex
ADMIN_USER="${CODEX_ADMIN_USER:-${SUDO_USER:-}}"

log() { printf '==> %s\n' "$1"; }
fail() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  fail "run this script as root (e.g. 'sudo $0')"
fi

if [ ! -f "$REPO_DIR/deployment/codex-bridge-service.py" ]; then
  fail "DPIA_REPO_DIR ('$REPO_DIR') does not look like an ms-dpia-agents checkout"
fi

# ---------------------------------------------------------------------------
# 1. Dedicated, unprivileged user with its own persistent HOME.
#    No sudo group, no docker group, no login shell.
# ---------------------------------------------------------------------------
if id "$SERVICE_USER" >/dev/null 2>&1; then
  log "User '$SERVICE_USER' already exists; leaving its groups untouched"
else
  log "Creating dedicated system user '$SERVICE_USER' (home: $SERVICE_HOME, no shell, no sudo/docker group)"
  useradd --system --user-group \
    --home-dir "$SERVICE_HOME" --create-home \
    --shell /usr/sbin/nologin \
    --comment "DPIA Codex Bridge (unprivileged, no sudo, no docker)" \
    "$SERVICE_USER"
fi

# Defensive check: refuse to proceed if the account was somehow granted sudo
# or docker group membership by something else on the host.
for risky_group in sudo docker wheel adm; do
  if id -nG "$SERVICE_USER" 2>/dev/null | tr ' ' '\n' | grep -qx "$risky_group"; then
    fail "'$SERVICE_USER' is a member of '$risky_group'; remove it before continuing (this service must never have sudo or Docker access)"
  fi
done

install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0750 "$SERVICE_HOME"

# ---------------------------------------------------------------------------
# 2. Make an already-authenticated Codex CLI reachable for the dedicated
#    user, WITHOUT copying any credentials and without widening access to
#    the admin account's home directory beyond the single binary path.
# ---------------------------------------------------------------------------
if command -v codex >/dev/null 2>&1 && sudo -u "$SERVICE_USER" env -i PATH="$PATH" command -v codex >/dev/null 2>&1; then
  log "codex already resolves on PATH for '$SERVICE_USER'; skipping ACL setup"
elif [ -n "$ADMIN_USER" ]; then
  log "Locating the 'codex' executable already authenticated as '$ADMIN_USER'"
  CODEX_BIN="$(sudo -u "$ADMIN_USER" -i bash -lc 'command -v codex' 2>/dev/null || true)"
  if [ -z "$CODEX_BIN" ]; then
    log "WARNING: could not resolve 'codex' for '$ADMIN_USER'. Set CODEX_ADMIN_USER to the account that ran 'codex login --device-auth', or install Codex CLI system-wide (e.g. 'npm install -g' with a system-wide Node.js) and re-run this script."
  else
    log "Granting '$SERVICE_USER' read+execute traversal to the exact path chain leading to $CODEX_BIN (no other access to '$ADMIN_USER' home is granted)"
    path="$CODEX_BIN"
    chain=()
    while [ "$path" != "/" ] && [ -n "$path" ]; do
      chain+=("$path")
      path="$(dirname "$path")"
    done
    for p in "${chain[@]}"; do
      if ! command -v setfacl >/dev/null 2>&1; then
        fail "'setfacl' (package acl) is required to grant minimal access without widening home directory permissions; install it and re-run"
      fi
      setfacl -m "u:${SERVICE_USER}:rx" "$p"
    done
    ln -sf "$CODEX_BIN" /usr/local/bin/codex
    log "Linked /usr/local/bin/codex -> $CODEX_BIN"
  fi
else
  log "WARNING: no CODEX_ADMIN_USER/SUDO_USER available to locate 'codex'. Re-run with CODEX_ADMIN_USER=<account that ran 'codex login'> set, or install Codex CLI system-wide."
fi

# ---------------------------------------------------------------------------
# 3. Install the systemd unit (RuntimeDirectory/StateDirectory handle
#    /run/dpia-codex and /var/lib/dpia-codex ownership automatically on every
#    start; this script only needs to drop the unit file in place).
# ---------------------------------------------------------------------------
log "Installing systemd unit"
install -m 0644 "$REPO_DIR/deployment/dpia-codex-bridge.service" /etc/systemd/system/dpia-codex-bridge.service
systemctl daemon-reload

# ---------------------------------------------------------------------------
# 4. Never touch AppArmor, Docker, or credentials automatically.
# ---------------------------------------------------------------------------
log "Not modifying AppArmor policy, sysctls, Docker, or any credentials (by design)"

cat <<EOF

Installation steps completed:
  - User:            $SERVICE_USER (home: $SERVICE_HOME, no sudo, no docker)
  - Runtime socket:  $RUNTIME_DIR (created by systemd RuntimeDirectory= on start)
  - State directory: $SERVICE_HOME (created by systemd StateDirectory= on start)
  - Unit installed:  /etc/systemd/system/dpia-codex-bridge.service
  - DPIA_CODEX_ENABLED remains 'false' (unchanged default; execution stays refused)

Remaining steps, to be run deliberately by an administrator (NOT by this
script, and NOT automatically by any deployment pipeline):

  1. Authenticate Codex CLI as the dedicated user (its own ChatGPT session,
     never copied from any personal account):
       sudo -u $SERVICE_USER HOME=$SERVICE_HOME codex login --device-auth
       sudo -u $SERVICE_USER HOME=$SERVICE_HOME codex login status
       # Expect: "Logged in using ChatGPT"

  2. Start the Bridge (still with DPIA_CODEX_ENABLED=false) and confirm the
     isolation self-test result in the logs:
       sudo systemctl start dpia-codex-bridge
       journalctl -u dpia-codex-bridge -n 20 --no-pager
       # Look for: "Codex Bridge started (enabled=False, isolation_verified=...)"
       # isolation_verified must be True before you ever enable execution.

  3. Only once isolation_verified=True and authentication is confirmed,
     enable execution and persist the service across reboots:
       sudo systemctl edit dpia-codex-bridge
       # Add: Environment="DPIA_CODEX_ENABLED=true"
       sudo systemctl enable --now dpia-codex-bridge

  4. Mount the socket into the authorized Agents containers (prepared,
     conditional on $RUNTIME_DIR existing, in .github/workflows/aws.yml) and
     enable Codex from /integrations in DPIA Agents only after the above
     steps are verified.
EOF
