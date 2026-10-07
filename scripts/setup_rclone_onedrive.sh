#!/usr/bin/env bash
set -euo pipefail

if ! command -v rclone >/dev/null 2>&1; then
  echo "Install rclone on this laptop first (version 1.50 or newer)." >&2
  exit 1
fi
if ! command -v ssh >/dev/null 2>&1 || ! command -v scp >/dev/null 2>&1; then
  echo "OpenSSH client (ssh and scp) is required." >&2
  exit 1
fi

read -r -p "Pi SSH target (for example pi@eclipsis-pi): " pi_target
if [[ -z "$pi_target" ]]; then
  echo "An SSH target is required." >&2
  exit 1
fi

cat <<'INSTRUCTIONS'
In the rclone wizard, create these two remotes:
  1. eclipsis-onedrive (type OneDrive): complete Microsoft OAuth in your laptop browser.
  2. eclipsis-crypt (type crypt): underlying remote eclipsis-onedrive:, standard filename
     encryption enabled, and a strong password plus salt saved OUTSIDE the Pi.
Do not paste either secret into a command or a terminal transcript.
INSTRUCTIONS
rclone config

if ! rclone listremotes | grep -Fxq 'eclipsis-onedrive:'; then
  echo "The eclipsis-onedrive remote was not found in rclone config." >&2
  exit 1
fi
if ! rclone listremotes | grep -Fxq 'eclipsis-crypt:'; then
  echo "The eclipsis-crypt remote was not found in rclone config." >&2
  exit 1
fi

rclone about eclipsis-onedrive: >/dev/null
rclone mkdir eclipsis-crypt:eclipsis

config_file="$(rclone config file | tail -n 1)"
if [[ ! -f "$config_file" ]]; then
  echo "Could not locate the rclone configuration file." >&2
  exit 1
fi
chmod 600 "$config_file"
ssh "$pi_target" 'mkdir -p "$HOME/.config/rclone" && chmod 700 "$HOME/.config/rclone"'
scp "$config_file" "$pi_target:.config/rclone/rclone.conf"
ssh "$pi_target" 'chmod 600 "$HOME/.config/rclone/rclone.conf"'

echo "rclone OAuth and crypt configuration copied securely to $pi_target."
echo "Keep the crypt password and salt in an offline password manager; without them the backups cannot be restored."
