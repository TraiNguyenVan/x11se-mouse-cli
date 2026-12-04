#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run this setup script once with sudo." >&2
  exit 1
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
rule_file="$script_dir/../udev/70-x11se-hidraw.rules"

if ! command -v udevadm >/dev/null; then
  echo "udevadm is required. On Debian, install the udev package." >&2
  exit 1
fi

groupadd --system --force x11se-mouse

# Clean up legacy 99- rule if present
rm -f /etc/udev/rules.d/99-x11se-hidraw.rules

install -Dm644 "$rule_file" /etc/udev/rules.d/70-x11se-hidraw.rules

udevadm control --reload-rules

echo "Installed the X11SE hidraw rule. Reconnect the receiver or USB cable to apply it."
