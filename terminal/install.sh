#!/usr/bin/env bash
# Installs the `lockin` command for the current user (no root needed).
#   ./install.sh            install
#   ./install.sh --timer    install and turn on reminders (systemd user timer)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${XDG_DATA_HOME:-$HOME/.local/share}/lockin/app"
bin="$HOME/.local/bin"
mkdir -p "$app" "$bin"
install -m 755 "$here/lockin.py" "$app/lockin.py"
install -m 644 "$here/../shared/lockin_core.py" "$app/lockin_core.py"
ln -sf "$app/lockin.py" "$bin/lockin"
echo "Installed: $bin/lockin"
case ":$PATH:" in *":$bin:"*) ;; *) echo "Add $bin to your PATH to run 'lockin' from anywhere.";; esac
if [[ "${1:-}" == "--timer" ]]; then
  "$bin/lockin" install-timer
else
  echo "For reminders when LockIN is closed: lockin install-timer"
fi
