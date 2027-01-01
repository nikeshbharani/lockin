#!/usr/bin/env bash
# Installs the `lockin` command for the current user (no root needed) and turns on reminders.
#   ./install.sh                  install + reminders (a systemd user timer that runs every minute)
#   ./install.sh --no-timer       install without reminders (turn on later with: lockin install-timer)
# It also adds LockIN to the app launcher, and on Omarchy a key to open it (Super + Shift + L, if it's free) and a
# widget on the bar. Run in a terminal, it asks before adding the key and the widget.
#   --key "SUPER + SHIFT + L"     another key          --no-key       no key
#   --no-launcher                 not in the launcher  --no-bar       no bar widget (Omarchy)
# Re-run any time to update. Turn reminders off with: lockin remove-timer
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="${XDG_DATA_HOME:-$HOME/.local/share}/lockin/app"
bin="$HOME/.local/bin"
timer=yes launcher=yes key="SUPER + SHIFT + L" key_asked=no barwidget=yes
while (($#)); do
  case "$1" in
    --no-timer) timer=no ;;
    --timer) ;;  # the old opt-in flag; reminders are on by default now
    --no-launcher) launcher=no ;;
    --no-key) key="" ;;
    --key) [[ $# -ge 2 ]] || { echo "--key needs a key, like --key \"SUPER + SHIFT + L\""; exit 2; }; key="$2"; key_asked=yes; shift ;;
    --key=*) key="${1#--key=}"; key_asked=yes ;;
    --no-bar) barwidget=no ;;
    *) echo "Unknown option: $1 (use --no-timer, --key, --no-key, --no-launcher or --no-bar)"; exit 2 ;;
  esac
  shift
done
mkdir -p "$app" "$bin"
install -m 644 "$here"/../shared/lockin_*.py "$here"/lockin_*.py "$app/"
install -m 755 "$here/lockin.py" "$app/lockin.py"
install -m 644 "$here/../windows/lockin.png" "$app/lockin.png"   # icon for reminder notifications and the launcher
rm -f "$app/lockin_build.py"
python3 "$here/../shared/lockin_report.py" stamp "$app" || true   # which commit this is, when installed from git
ln -sf "$app/lockin.py" "$bin/lockin"
short_bin="${bin/#$HOME/\~}"
note() { sed 's/^/> /'; }  # sub-lines under "Installed:"
echo "Installed: $short_bin/lockin"
"$app/lockin.py" --version 2>/dev/null | note || true
case ":$PATH:" in *":$bin:"*) ;; *) echo "Add $short_bin to your PATH to run 'lockin' from anywhere." | note;; esac
if [[ "$timer" == yes ]]; then
  "$app/lockin.py" install-timer | note || true  # install still succeeds without reminders; the message says why
else
  printf 'Reminders off (--no-timer).\nTo turn them on: lockin install-timer\n' | note
fi

# ---- the launcher, a key and the bar ----
asking=no; [[ -t 0 && -t 1 ]] && asking=yes
ask() {  # ask "Question" default(y/n): yes or no, the default when not run in a terminal
  local answer
  [[ $asking == yes ]] || { [[ $2 == y ]]; return; }
  read -r -p "$1 [$( [[ $2 == y ]] && echo Y/n || echo y/N )] " answer || answer=""
  answer=${answer:-$2}
  [[ ${answer,,} == y* ]]
}
omarchy=no
command -v omarchy >/dev/null 2>&1 && [[ -d "$HOME/.config/omarchy" ]] && omarchy=yes

# "super+shift+l" -> "SUPER + SHIFT + L"; nothing if it doesn't look like a key combination
normal_key() {
  local raw="${1^^}" part mods=() main=""
  raw="${raw//+/ }"
  for part in $raw; do
    case "$part" in
      SUPER|SHIFT|CTRL|ALT) mods+=("$part") ;;
      CONTROL) mods+=("CTRL") ;;
      *) [[ -z $main && $part =~ ^[A-Z0-9_]+$ ]] || return 1; main="$part" ;;
    esac
  done
  [[ -n $main && ${#mods[@]} -gt 0 ]] || return 1
  local joined="" m  # in Omarchy's order, once each
  for m in SUPER SHIFT CTRL ALT; do [[ " ${mods[*]} " == *" $m "* ]] && joined+="$m + "; done
  printf '%s%s\n' "$joined" "$main"
}
# What an Omarchy key combination is bound to already (other than LockIN), as `omarchy menu keybindings` shows it
key_taken() {
  local mods="${1% + *}" main="${1##* + }"
  mods="${mods// + / }"
  omarchy menu keybindings --print 2>/dev/null | grep -E "^${mods} \+ ${main}( |/|$)" | grep -v "→ LockIN$" | head -1 || true
}

if [[ $omarchy == yes ]]; then
  if [[ $launcher == yes ]]; then
    if omarchy tui install "LockIN" "$bin/lockin" tile "$app/lockin.png" >/dev/null 2>&1; then
      echo "In the app launcher (Super + Space): LockIN" | note
    else
      echo "Couldn't add LockIN to the app launcher (omarchy tui install failed)." | note
    fi
    # Its icon drawn in the theme's colors like Omarchy's own, for the papercraft and arcade icon sets (laid over
    # them icon by icon); redrawn now, and by Omarchy on every theme switch. The `original` set keeps lockin.png.
    for set in papercraft arcade; do
      install -D -m 644 "$here/omarchy/icons/$set/lockin.svg.tpl" "$HOME/.config/omarchy/icons/$set/lockin.svg.tpl"
    done
    omarchy-theme-set-icons >/dev/null 2>&1 || true
  fi

  bindings="$HOME/.config/hypr/bindings.lua"
  mark="-- added by LockIN's install.sh"
  if [[ -n $key && -f $bindings ]]; then
    while :; do
      chosen=$(normal_key "$key") || chosen=""
      taken=""; [[ -n $chosen ]] && taken=$(key_taken "$chosen")
      if [[ -n $chosen && -z $taken ]]; then
        if [[ $key_asked == yes ]] || ask "Open LockIN with $chosen?" y; then break; fi
        [[ $asking == yes ]] || { key=""; break; }
        read -r -p "Another key (like SUPER + SHIFT + T), or Enter for none: " key || key=""
      else
        if [[ -z $chosen ]]; then echo "\"$key\" isn't a key combination, like SUPER + SHIFT + L." | note
        else echo "$chosen is already used: ${taken%%  *} → ${taken##*→ }" | note; fi
        [[ $asking == yes ]] || { key=""; break; }
        read -r -p "Another key (like SUPER + SHIFT + T), or Enter for none: " key || key=""
      fi
      [[ -n $key ]] || break
      key_asked=yes
    done
    if [[ -n $key ]]; then
      before=$(hyprctl configerrors 2>/dev/null || true)
      cp "$bindings" "$bindings.lockin-backup"
      # Theirs, without a line from an earlier install (-e: the mark starts with --). Only written back if that
      # worked, and through the file, so a bindings.lua linked from elsewhere stays linked.
      rc=0; grep -vF -e "$mark" "$bindings.lockin-backup" > "$bindings.lockin-new" || rc=$?
      if ((rc > 1)); then
        rm -f "$bindings.lockin-new"
        echo "Couldn't read ~/.config/hypr/bindings.lua, so no key was added." | note
        key=""
      else
        printf 'o.bind("%s", "LockIN", { tui = "%s", focus = true })  %s\n' "$chosen" "$bin/lockin" "$mark" >> "$bindings.lockin-new"
        cat "$bindings.lockin-new" > "$bindings"
        rm -f "$bindings.lockin-new"
      fi
    fi
    if [[ -n $key ]]; then
      hyprctl reload >/dev/null 2>&1 || true
      after=$(hyprctl configerrors 2>/dev/null || true)
      if [[ "$after" != "$before" ]]; then
        cp "$bindings.lockin-backup" "$bindings"
        hyprctl reload >/dev/null 2>&1 || true
        echo "Hyprland didn't take the key, so bindings.lua is as it was. Its error: ${after%%$'\n'*}" | note
      else
        echo "Opens with $chosen (the line is at the end of ~/.config/hypr/bindings.lua)" | note
      fi
    fi
  elif [[ -z $key ]]; then
    if grep -qF -e "$mark" "$bindings" 2>/dev/null; then
      echo "A key from an earlier install is still in ~/.config/hypr/bindings.lua (the line ending \"$mark\")." | note
    fi
  fi

  if [[ $barwidget == yes ]] && ask "Put LockIN on the bar (today's tasks, ticked from there)?" y; then
    plugin="$HOME/.config/omarchy/plugins/lockin.today"
    rm -rf "$plugin"
    mkdir -p "$plugin/i18n"
    install -m 644 "$here/omarchy/lockin.today/manifest.json" "$plugin/manifest.json"
    install -m 644 "$here/omarchy/lockin.today/i18n/"*.json "$plugin/i18n/"
    sed "s|@LOCKIN@|$bin/lockin|" "$here/omarchy/lockin.today/BarWidget.qml" > "$plugin/BarWidget.qml"
    # The running shell finds it once told to look (which also reloads an updated one). A plugin added by hand starts
    # disabled: enabling it puts it on the right. One enabled already stays where it was put.
    omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
    placed=no
    if ! said=$(omarchy plugin validate "$plugin" 2>&1); then :
    elif omarchy plugin list 2>/dev/null | grep -qE '^lockin\.today +enabled'; then
      said=$(omarchy bar put lockin.today 2>&1) && placed=yes
    else
      said=$(omarchy plugin enable lockin.today --section right 2>&1) && placed=yes
    fi
    if [[ $placed == yes ]]; then
      echo "On the bar: click it for today's tasks" | note
    else
      echo "Couldn't put LockIN on the bar${said:+: ${said##*$'\n'}}" | note
    fi
  fi
else
  if [[ $launcher == yes ]]; then
    apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    mkdir -p "$apps"
    cat > "$apps/lockin.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=LockIN
Comment=Today's tasks and routines
Exec=$bin/lockin
Icon=$app/lockin.png
Terminal=true
Categories=Utility;
EOF
    echo "In your app menu: LockIN" | note
  fi
  if [[ -n $key ]]; then
    echo "To open it with a key, add a shortcut in your desktop's keyboard settings that runs it in a terminal," | note
    echo "for example: your-terminal -e $bin/lockin  (${key,,} is a good choice where it's free)" | note
  fi
  if command -v waybar >/dev/null 2>&1; then echo "Waybar: see the README for a module showing today's tasks." | note; fi
fi
