# X11SE Mouse CLI

A command-line tool for tuning the Attack Shark X11SE on Linux. It uses Python 3.10+ and the standard library.

## Install on Debian

```sh
sudo apt install git python3 udev
git clone https://github.com/TraiNguyenVan/x11se-mouse-cli.git
cd x11se-mouse-cli
./bin/x11se-mouse --help
```

For **USB cable or 2.4 GHz receiver**, install the udev rule and reconnect the cable or receiver.

```sh
sudo ./scripts/install-udev-rule.sh
./bin/x11se-mouse devices
```

An active local logind session gets access through udev. For **SSH or headless use**, add your account to the dedicated group, then log out and back in.

```sh
sudo usermod -aG x11se-mouse "$USER"
```

For **Bluetooth**, install BlueZ and ensure its service is running. Pair and connect the mouse using `bluetoothctl`. The CLI uses `bluetoothctl` and `busctl` for Bluetooth, which Debian provides through `bluez` and `systemd` respectively. Bluetooth does not need the USB udev rule.

```sh
sudo apt install bluez systemd
```

To call `x11se-mouse` from anywhere, optionally create a symlink from the checkout. Keep the checkout in place and use a shell with `~/.local/bin` on its PATH.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/bin/x11se-mouse" ~/.local/bin/x11se-mouse
```

## Commands

```sh
./bin/x11se-mouse devices
./bin/x11se-mouse status
./bin/x11se-mouse status --json
./bin/x11se-mouse set-dpi 800
./bin/x11se-mouse set-polling 500
./bin/x11se-mouse set-light-color '#ff0000'
./bin/x11se-mouse set-light-power off
```

## Interactive TUI

Run with no command (or explicitly `./bin/x11se-mouse tui`) in a terminal to open the dashboard.

| Key | Action |
| --- | --- |
| `d` | Set the active DPI: pick a verified value or type a custom one |
| `p` | Set the polling rate to 125, 250, 500, or 1000 Hz |
| `c` | Set the LED color from a palette or a `#RRGGBB` value |
| `o` | Toggle the LED on or off |
| `a` | Apply one of the seven saved DPI presets |
| `v` | Show detected devices and model capabilities |
| `r` | Refresh status now |
| `?` | Toggle help |
| `q` | Quit |

The dashboard refreshes every 5 seconds over USB/receiver and every 30 seconds over Bluetooth. Every TUI setting change uses the same verified CLI path, and quitting waits for an in-flight write to finish. If stdin/stdout is not a terminal, no-argument invocations print help and exit with status 2.

| Connection | DPI | Polling rate | Lighting |
| --- | --- | --- | --- |
| USB cable | Yes | Yes | — |
| 2.4 GHz receiver | Yes | Yes | Yes |
| Bluetooth | Yes | Fixed by hardware (about 125 Hz) | Yes |

Saved presets live in `$XDG_CONFIG_HOME/x11se-mouse/presets.json` (default `~/.config/x11se-mouse/presets.json`). Cached status lives in `$XDG_STATE_HOME/x11se-mouse/status.json` (default `~/.local/state/x11se-mouse/status.json`).

If the CLI is denied permission to open a default directory, or the directory fails an ownership or permission check, the CLI uses the private `~/.x11se-mouse` folder for the affected file. Explicit XDG paths must pass the checks. If you restore the default directory's permissions, it takes precedence again. To keep using presets you saved in the fallback folder, copy `presets.json` to the default config path.

## Remove

Remove the optional symlink and checkout. If you installed the USB rule, remove it and reconnect the cable or receiver after reloading udev.

```sh
sudo rm /etc/udev/rules.d/70-x11se-hidraw.rules
sudo udevadm control --reload-rules
```

## Development

```sh
python3 -m unittest discover -s tests -v
```

See [DEVELOPING.md](DEVELOPING.md) for protocol details. Licensed under the [MIT License](LICENSE).
