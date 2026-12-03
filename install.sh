#!/bin/sh
# Install hermes-upgrade for the current user. POSIX sh; no root needed.
#   ./install.sh                copy the tool to ~/.local/bin, write a default config if absent
#   ./install.sh --with-timer   also install and enable the weekly check timer (systemd --user)
#   ./install.sh --uninstall    remove the tool and the timer units; the config is kept
# Env: HERMES_UPGRADE_BIN_DIR (default ~/.local/bin), XDG_CONFIG_HOME (default ~/.config)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
bin_dir=${HERMES_UPGRADE_BIN_DIR:-$HOME/.local/bin}
conf_home=${XDG_CONFIG_HOME:-$HOME/.config}
conf_dir=$conf_home/hermes-upgrade
unit_dir=$conf_home/systemd/user
with_timer=0
uninstall=0

for arg in "$@"; do
  case "$arg" in
    --with-timer) with_timer=1 ;;
    --uninstall) uninstall=1 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$uninstall" -eq 1 ]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now hermes-upgrade-check.timer >/dev/null 2>&1 || true
  fi
  rm -f "$unit_dir/hermes-upgrade-check.service" "$unit_dir/hermes-upgrade-check.timer"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  rm -f "$bin_dir/hermes-upgrade"
  echo "removed $bin_dir/hermes-upgrade and the timer units"
  echo "kept $conf_dir (delete it by hand if you want it gone)"
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1 ||
   ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "install.sh: Python 3.11 or newer is required" >&2
  exit 1
fi

mkdir -p "$bin_dir"
install -m 755 "$here/hermes-upgrade" "$bin_dir/hermes-upgrade"
echo "installed $bin_dir/hermes-upgrade"

mkdir -p "$conf_dir"
if [ -e "$conf_dir/config.toml" ]; then
  echo "kept existing $conf_dir/config.toml"
else
  cp "$here/config.example.toml" "$conf_dir/config.toml"
  echo "wrote $conf_dir/config.toml (all keys commented out = defaults)"
fi

if [ "$with_timer" -eq 1 ]; then
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "install.sh: systemctl not found; cannot install the timer" >&2
    exit 1
  fi
  mkdir -p "$unit_dir"
  # ExecStart must name the real install path, which may differ from the unit's default.
  sed "s|^ExecStart=.*|ExecStart=$bin_dir/hermes-upgrade --check --notify|" \
    "$here/systemd/hermes-upgrade-check.service" > "$unit_dir/hermes-upgrade-check.service"
  cp "$here/systemd/hermes-upgrade-check.timer" "$unit_dir/hermes-upgrade-check.timer"
  systemctl --user daemon-reload
  systemctl --user enable --now hermes-upgrade-check.timer
  echo "enabled hermes-upgrade-check.timer (weekly)"
fi

case ":$PATH:" in
  *":$bin_dir:"*) ;;
  *) echo "note: $bin_dir is not on your PATH" ;;
esac
