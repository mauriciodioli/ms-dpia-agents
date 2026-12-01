#!/usr/bin/env bash
# Manual installation from a trusted checkout. Does not start the service.
set -euo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

SERVICE_USER=dpia-codex
SERVICE_HOME=/var/lib/dpia-codex
INSTALL_ROOT=/opt/dpia-codex
NODE_VERSION=26.13.1
CODEX_VERSION=0.172.0

fail() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || fail 'Run as root.'
for utility in git python3 runuser sudo systemctl systemd-analyze systemd-tmpfiles; do
  command -v "$utility" >/dev/null || fail "Missing required program: $utility"
done

SCRIPT_DIR="$(dirname -- "$(realpath -- "$0")")"
DPIA_REPO_DIR="$(printenv DPIA_REPO_DIR || true)"
if [ -z "$DPIA_REPO_DIR" ]; then DPIA_REPO_DIR="$SCRIPT_DIR/.."; fi
REPO_DIR="$(realpath -e -- "$DPIA_REPO_DIR")"
REPO_ROOT="$(git -c "safe.directory=$REPO_DIR" -C "$REPO_DIR" rev-parse --show-toplevel 2>/dev/null)" ||
  fail 'DPIA_REPO_DIR must point to a trusted Git checkout.'
if [[ "$(realpath -e -- "$REPO_ROOT")" != "$REPO_DIR" || "$SCRIPT_DIR" != "$REPO_DIR/deployment" ||
      ! -f "$SCRIPT_DIR/codex-bridge-service.py" || ! -f "$SCRIPT_DIR/dpia-codex-bridge.service" ||
      ! -f "$SCRIPT_DIR/dpia-codex-tmpfiles.conf" ]]; then
  fail 'The installer and deployment files must be in the same ms-dpia-agents checkout.'
fi

id "$SERVICE_USER" >/dev/null 2>&1 || fail "Missing dedicated account: $SERVICE_USER"
IFS=: read -r _ _ uid gid _ account_home _ < <(getent passwd "$SERVICE_USER")
if [[ "$uid" -eq 0 || "$gid" -eq 0 || "$account_home" != "$SERVICE_HOME" ||
      "$(id -gn "$SERVICE_USER")" != "$SERVICE_USER" ||
      "$(id -G "$SERVICE_USER")" != "$gid" ]]; then
  fail 'The dedicated account must have its own group, dedicated HOME and no supplemental groups.'
fi
if sudo -n -l -U "$SERVICE_USER" >/dev/null 2>&1; then
  fail 'The dedicated account has sudo privileges.'
fi

[[ ! -L "$SERVICE_HOME" && ! -L "$INSTALL_ROOT" ]] || fail 'Unexpected symlink at an installation root.'
[[ -d "$SERVICE_HOME" && "$(stat -c '%u:%g' "$SERVICE_HOME")" == "$uid:$gid" ]] ||
  fail 'The existing HOME must belong to the dedicated account.'
chmod 0700 "$SERVICE_HOME"
install -d -o root -g root -m 0755 "$INSTALL_ROOT" "$INSTALL_ROOT/workspace"
[ "$(realpath -e -- "$INSTALL_ROOT/workspace")" = "$INSTALL_ROOT/workspace" ] ||
  fail 'The workspace must be a real directory.'
[[ -z "$(find "$INSTALL_ROOT/workspace" -mindepth 1 -print -quit)" ]] ||
  fail 'The dedicated working directory must stay empty.'

stage="$(mktemp -d "$INSTALL_ROOT/.install.XXXXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
runtime="$SERVICE_HOME/.nvm/versions/node/v$NODE_VERSION"
[[ "$(realpath -e -- "$runtime")" == "$runtime" ]] ||
  fail "Expected existing NVM runtime at $runtime"
node="$(realpath -e -- "$runtime/bin/node")"
codex="$(realpath -e -- "$runtime/bin/codex")"
[[ "$node" == "$runtime/"* && "$codex" == "$runtime/"* ]] ||
  fail 'Node and Codex must resolve inside the dedicated NVM runtime.'
[[ -x "$node" && -x "$codex" ]] || fail 'Node or Codex is not executable.'
unsafe="$(find "$SERVICE_HOME/.nvm" -not -type l -perm /022 -print -quit)"
[ -z "$unsafe" ] || fail 'The NVM installation must not be writable by group or others.'

run_dedicated() {
  runuser -u "$SERVICE_USER" -- env -i HOME="$SERVICE_HOME" \
    CODEX_HOME="$SERVICE_HOME/.codex" PATH="$runtime/bin:/usr/bin:/bin" "$@"
}
[ "$(run_dedicated "$runtime/bin/node" --version)" = "v$NODE_VERSION" ] ||
  fail 'Node.js version verification failed.'
[ "$(run_dedicated "$runtime/bin/codex" --version)" = "codex-cli $CODEX_VERSION" ] ||
  fail 'Codex CLI version verification failed.'

systemd-analyze verify "$SCRIPT_DIR/dpia-codex-bridge.service"
if [[ "$(readlink -- "$INSTALL_ROOT/runtime" || true)" != "$runtime" ]]; then
  ln -s -- "$runtime" "$stage/runtime-link"
  mv -Tf -- "$stage/runtime-link" "$INSTALL_ROOT/runtime"
fi
install -o root -g root -m 0644 "$SCRIPT_DIR/codex-bridge-service.py" "$stage/bridge.py"
mv -Tf -- "$stage/bridge.py" "$INSTALL_ROOT/bridge.py"
install -o root -g root -m 0644 "$SCRIPT_DIR/dpia-codex-bridge.service" \
  /etc/systemd/system/dpia-codex-bridge.service
install -o root -g root -m 0644 "$SCRIPT_DIR/dpia-codex-tmpfiles.conf" \
  /etc/tmpfiles.d/dpia-codex.conf
systemd-tmpfiles --create /etc/tmpfiles.d/dpia-codex.conf
systemctl daemon-reload

cat <<'NEXT'

Installed. The unit defaults to DPIA_CODEX_ENABLED=false.
Follow docs/CODEX_BRIDGE_SETUP.md to check the existing login, verify isolation
and activate the integration. After changing the unit or a drop-in, use
systemctl daemon-reload and explicitly restart dpia-codex-bridge.service.
NEXT
