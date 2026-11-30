#!/usr/bin/env bash
# Manual installation from a trusted checkout. Does not start the service.
set -euo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

SERVICE_USER=dpia-codex
SERVICE_HOME=/var/lib/dpia-codex
INSTALL_ROOT=/opt/dpia-codex
NODE_VERSION=24.22.3
CODEX_VERSION=0.172.0

fail() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || fail 'Run as root.'
for utility in git curl tar xz sha256sum runuser sudo systemctl systemd-analyze bwrap; do
  command -v "$utility" >/dev/null || fail "Missing required program: $utility"
done

SCRIPT_DIR="$(dirname -- "$(realpath -- "$0")")"
DPIA_REPO_DIR="$(printenv DPIA_REPO_DIR || true)"
if [ -z "$DPIA_REPO_DIR" ]; then DPIA_REPO_DIR="$SCRIPT_DIR/.."; fi
REPO_DIR="$(realpath -e -- "$DPIA_REPO_DIR")"
REPO_ROOT="$(git -c "safe.directory=$REPO_DIR" -C "$REPO_DIR" rev-parse --show-toplevel 2>/dev/null)" ||
  fail 'DPIA_REPO_DIR must point to a trusted Git checkout.'
if [[ "$(realpath -e -- "$REPO_ROOT")" != "$REPO_DIR" || "$SCRIPT_DIR" != "$REPO_DIR/deployment" ||
      ! -f "$SCRIPT_DIR/codex-bridge-service.py" || ! -f "$SCRIPT_DIR/dpia-codex-bridge.service" ]]; then
  fail 'The installer and deployment files must be in the same ms-dpia-agents checkout.'
fi

case "$(uname -m)" in
  x86_64) arch=x64; node_sha=4f2b175a6d53a5c617a80dba2676238a0688cef28c6da4eba35c7d844e66fcfb ;;
  aarch64) arch=arm64; node_sha=6e51a2ada00f0011cc266f65d98922b403d7ad88f809ca2aa615a5fe1ce6e86c ;;
  *) fail 'Supported AWS Linux architectures: x86_64 and aarch64.' ;;
esac

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --user-group --home-dir "$SERVICE_HOME" \
    --shell /usr/sbin/nologin --comment 'DPIA Codex Bridge' "$SERVICE_USER"
fi
IFS=: read -r _ _ uid gid _ account_home account_shell < <(getent passwd "$SERVICE_USER")
if [[ "$uid" -eq 0 || "$gid" -eq 0 || "$account_home" != "$SERVICE_HOME" ||
      "$account_shell" != /usr/sbin/nologin || "$(id -gn "$SERVICE_USER")" != "$SERVICE_USER" ||
      "$(id -G "$SERVICE_USER")" != "$gid" ]]; then
  fail 'The dedicated account must have its own group, dedicated HOME, no shell and no supplemental groups.'
fi
# sudo versions may return either 0 or 1 for an explicit policy denial.
# Accept only the complete, locale-stable denial for this account and host.
sudo_status=0
sudo_policy="$(LC_ALL=C sudo -n -l -U "$SERVICE_USER" 2>&1)" || sudo_status=$?
if [[ "$sudo_status" != 0 && "$sudo_status" != 1 ]]; then
  fail 'Unable to verify dedicated account sudo policy.'
fi
if [[ ! "$sudo_policy" =~ ^User\ dpia-codex\ is\ not\ allowed\ to\ run\ sudo\ on\ [a-zA-Z0-9._-]+\.$ ]]; then
  fail 'Dedicated account sudo privileges or ambiguous sudo policy; refusing installation.'
fi

[[ ! -L "$SERVICE_HOME" && ! -L "$INSTALL_ROOT" ]] || fail 'Unexpected symlink at an installation root.'
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0700 "$SERVICE_HOME"
install -d -o root -g root -m 0755 "$INSTALL_ROOT" "$INSTALL_ROOT/workspace"
[ "$(realpath -e -- "$INSTALL_ROOT/workspace")" = "$INSTALL_ROOT/workspace" ] ||
  fail 'The workspace must be a real directory.'
[[ -z "$(find "$INSTALL_ROOT/workspace" -mindepth 1 -print -quit)" ]] ||
  fail 'The dedicated working directory must stay empty.'

stage="$(mktemp -d "$INSTALL_ROOT/.install.XXXXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
archive="node-v$NODE_VERSION-linux-$arch.tar.xz"
runtime="$INSTALL_ROOT/node-$NODE_VERSION-codex-$CODEX_VERSION"
if [ ! -e "$runtime" ]; then
  curl --fail --silent --show-error --location --proto '=https' \
    --output "$stage/$archive" "https://nodejs.org/dist/v$NODE_VERSION/$archive"
  printf '%s  %s\n' "$node_sha" "$stage/$archive" | sha256sum --check --status
  mkdir "$stage/runtime"
  tar --extract --xz --file "$stage/$archive" --directory "$stage/runtime" \
    --strip-components=1 --no-same-owner --no-same-permissions
  env -i HOME="$stage" PATH="$stage/runtime/bin:/usr/bin:/bin" \
    "$stage/runtime/bin/npm" install --global --prefix "$stage/runtime" \
    --registry https://registry.npmjs.org --ignore-scripts --no-audit --no-fund \
    "@openai/codex@$CODEX_VERSION"
  mv -T -- "$stage/runtime" "$runtime"
fi

[[ -d "$runtime" && ! -L "$runtime" ]] || fail 'Unexpected runtime directory.'
node="$(realpath -e -- "$runtime/bin/node")"
codex="$(realpath -e -- "$runtime/bin/codex")"
[[ "$node" == "$runtime/"* && "$codex" == "$runtime/"* ]] ||
  fail 'Node and Codex must resolve inside the dedicated runtime.'
[[ -x "$node" && -x "$codex" ]] || fail 'Node or Codex is not executable.'
unsafe="$(find "$runtime" "$INSTALL_ROOT/workspace" \( ! -user root -o \( ! -type l -a -perm /022 \) \) -print -quit)"
[ -z "$unsafe" ] || fail 'The runtime and workspace must be owned by root and protected against service-user writes.'
cli_version="$(runuser -u "$SERVICE_USER" -- env -i HOME="$SERVICE_HOME" \
  CODEX_HOME="$SERVICE_HOME/.codex" PATH="$runtime/bin:/usr/bin:/bin" "$codex" --version)"
[ "$cli_version" = "codex-cli $CODEX_VERSION" ] || fail 'Codex CLI version verification failed.'
[ "$("$node" --version)" = "v$NODE_VERSION" ] || fail 'Node.js version verification failed.'

ln -s -- "$runtime" "$stage/runtime-link"
mv -Tf -- "$stage/runtime-link" "$INSTALL_ROOT/runtime"
install -o root -g root -m 0644 "$SCRIPT_DIR/codex-bridge-service.py" "$stage/bridge.py"
mv -Tf -- "$stage/bridge.py" "$INSTALL_ROOT/bridge.py"
systemd-analyze verify "$SCRIPT_DIR/dpia-codex-bridge.service"
install -o root -g root -m 0644 "$SCRIPT_DIR/dpia-codex-bridge.service" \
  /etc/systemd/system/dpia-codex-bridge.service
systemctl daemon-reload

cat <<'NEXT'

Installed. The unit defaults to DPIA_CODEX_ENABLED=false.
Follow docs/CODEX_BRIDGE_SETUP.md for the dedicated login, isolation check
and optional manual activation. After changing the unit or a drop-in, use
systemctl daemon-reload and explicitly restart dpia-codex-bridge.service.
NEXT
