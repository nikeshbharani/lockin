#!/usr/bin/env bash
# Installs the `lockin` command for the current user (no root needed) and turns on reminders.
#   ./install.sh              install + reminders (a systemd user timer that runs every minute)
#   ./install.sh --no-timer   install without reminders (turn on later with: lockin install-timer)
# Re-run any time to update. Turn reminders off with: lockin remove-timer
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${XDG_DATA_HOME:-$HOME/.local/share}/lockin/app"
bin="$HOME/.local/bin"
timer=yes
for arg in "$@"; do
  case "$arg" in
    --no-timer) timer=no ;;
    --timer) ;;  # the old opt-in flag; reminders are on by default now
    *) echo "Unknown option: $arg (use --no-timer)"; exit 2 ;;
  esac
done
mkdir -p "$app" "$bin"
install -m 755 "$here/lockin.py" "$app/lockin.py"
install -m 644 "$here/../shared/lockin_core.py" "$app/lockin_core.py"
install -m 644 "$here/../shared/lockin_history.py" "$app/lockin_history.py"
install -m 644 "$here/../windows/lockin.png" "$app/lockin.png"   # icon for reminder notifications
ln -sf "$app/lockin.py" "$bin/lockin"
short_bin="${bin/#$HOME/\~}"
note() { sed 's/^/> /'; }  # sub-lines under "Installed:"
echo "Installed: $short_bin/lockin"
case ":$PATH:" in *":$bin:"*) ;; *) echo "Add $short_bin to your PATH to run 'lockin' from anywhere." | note;; esac
if [[ "$timer" == yes ]]; then
  "$app/lockin.py" install-timer | note || true  # install still succeeds without reminders; the message says why
else
  printf 'Reminders off (--no-timer).\nTo turn them on: lockin install-timer\n' | note
fi
