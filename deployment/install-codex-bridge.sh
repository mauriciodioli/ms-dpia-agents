#!/usr/bin/env bash
# Manual installation from a trusted release directory. Does not start the service.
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
for utility in python3 runuser sudo systemctl systemd-analyze systemd-tmpfiles; do
  command -v "$utility" >/dev/null || fail "Missing required program: $utility"
done

[[ ! -L "$0" ]] || fail 'The installer must not be a symlink.'
SCRIPT_PATH="$(realpath -e -- "$0")"
SCRIPT_DIR="$(dirname -- "$SCRIPT_PATH")"
release_owner="${SUDO_UID:-0}"
[[ "$release_owner" =~ ^[0-9]+$ ]] || fail 'Invalid invoking user.'

check_release_path() {
  local path="$1" owner mode
  read -r owner mode < <(stat -c '%u %a' -- "$path")
  [[ "$owner" == 0 || "$owner" == "$release_owner" ]] ||
    fail "Unexpected owner for release path: $path"
  if (( (8#$mode & 022) != 0 )); then
    # A root-owned sticky directory such as /tmp protects its trusted children.
    if [[ ! -d "$path" || "$owner" != 0 ]] || (( (8#$mode & 01000) == 0 )); then
      fail "Release path is writable by group or others: $path"
    fi
  fi
}

directory="$SCRIPT_DIR"
while :; do
  check_release_path "$directory"
  [[ "$directory" == / ]] && break
  directory="$(dirname -- "$directory")"
done

for name in install-codex-bridge.sh codex-bridge-service.py dpia-codex-bridge.service dpia-codex-tmpfiles.conf; do
  file="$SCRIPT_DIR/$name"
  [[ -f "$file" && ! -L "$file" && -s "$file" ]] ||
    fail "Missing or invalid release file: $file"
  check_release_path "$file"
done
[[ "$SCRIPT_PATH" == "$SCRIPT_DIR/install-codex-bridge.sh" ]] ||
  fail 'Run the installer from its release directory.'
python3 - "$SCRIPT_DIR" <<'VALIDATE'
from pathlib import Path
import sys

release = Path(sys.argv[1])
bridge = release / 'codex-bridge-service.py'
compile(bridge.read_bytes(), str(bridge), 'exec')
tmpfiles = release / 'dpia-codex-tmpfiles.conf'
rules = [line.split() for line in tmpfiles.read_text().splitlines()
         if line.strip() and not line.lstrip().startswith('#')]
if rules != [['d', '/run/dpia-codex', '0750', 'dpia-codex', 'dpia-codex', '-']]:
    raise SystemExit('ERROR: Unexpected Codex Bridge tmpfiles rules.')
VALIDATE

id "$SERVICE_USER" >/dev/null 2>&1 || fail "Missing dedicated account: $SERVICE_USER"
IFS=: read -r _ _ uid gid _ account_home _ < <(getent passwd "$SERVICE_USER")
if [[ "$uid" -eq 0 || "$gid" -eq 0 || "$account_home" != "$SERVICE_HOME" ||
      "$(id -gn "$SERVICE_USER")" != "$SERVICE_USER" ||
      "$(id -G "$SERVICE_USER")" != "$gid" ]]; then
  fail 'The dedicated account must have its own group, dedicated HOME and no supplemental groups.'
fi
# Some sudo policies return success for a listing even when it reports denial.
# Require an explicit denial and reject listings with grants or unknown output.
sudo_status=0
sudo_policy="$(LC_ALL=C sudo -n -l -U "$SERVICE_USER" 2>&1)" || sudo_status=$?
if grep -Eq "^User $SERVICE_USER may run the following commands" <<< "$sudo_policy"; then
  fail 'The dedicated account has sudo privileges.'
fi
if [[ "$sudo_status" -gt 1 ]] || ! grep -Eq \
  "^(User $SERVICE_USER (is not allowed to run sudo|may not run sudo)|Sorry, user $SERVICE_USER (is not allowed to run sudo|may not run sudo)) on " \
  <<< "$sudo_policy"; then
  fail 'Could not verify that the dedicated account has no sudo privileges.'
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
Check the existing login and verify isolation before enabling the integration. After changing the unit or a drop-in, use
systemctl daemon-reload and explicitly restart dpia-codex-bridge.service.
NEXT
