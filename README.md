# X11SE Mouse CLI

X11SE Mouse CLI opens an interactive terminal dashboard for the Attack Shark X11SE on Linux. Check the connection and battery level, see the current settings, and adjust DPI, polling rate, and lighting as supported by your connection. It uses Python 3.10+ and the standard library.

## Quick start

Install with one command. See [Install](#install) for details and options.

```sh
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash
```

Connect your mouse, then run this in a terminal to open the dashboard.

```sh
x11se-mouse
```

You can also run `x11se-mouse tui` to open it explicitly. From a checkout, run `./bin/x11se-mouse`.

## Dashboard controls

Use the arrow keys or Tab to move through the action bar and menus. Shift+Tab moves backward, Enter selects, and Esc closes a dialog. The shortcuts below still work from the dashboard.

| Key | Action |
| --- | --- |
| `d` | Set the active DPI. Pick a verified value or press `t` in the picker to enter a custom value. |
| `p` | Set the polling rate to 125, 250, 500, or 1000 Hz |
| `c` | Set the LED color from a palette or a `#RRGGBB` value |
| `o` | Toggle the LED on or off |
| `a` | Apply one of the seven saved DPI presets |
| `v` | Show detected devices and model capabilities |
| `r` | Refresh status now |
| `?` | Toggle help |
| `q` | Quit |

The dashboard reads status on startup. Select **Refresh** or press `r` to get a fresh snapshot; there is no periodic refresh. The dashboard reads settings back before reporting a successful change. Quitting waits for any in-progress write to finish.

| Connection | DPI | Polling rate | Lighting |
| --- | --- | --- | --- |
| USB cable | Yes | Yes | — |
| 2.4 GHz receiver | Yes | Yes | Yes |
| Bluetooth | Yes | Fixed by hardware (about 125 Hz) | Yes |

## Install

The installer puts the CLI in `~/.local/share/x11se-mouse-cli`, links `x11se-mouse` into `~/.local/bin`, and sets up the USB udev rule and the `x11se-mouse` group with `sudo`.

To read the script before running it:

```sh
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh -o install.sh
less install.sh
bash install.sh
```

Re-run the [Quick start](#quick-start) install command to update. Flags go after `bash -s --`:

```sh
# show the plan without changing anything
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash -s -- --dry-run

# install a pinned tag, branch, or commit
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash -s -- --ref v0.1.0

# Bluetooth only: skip the USB udev rule and group
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash -s -- --no-udev

# never call apt-get
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash -s -- --no-deps
```

The installer checks for Python 3.10+, `udevadm`, and BlueZ, and on Debian or Ubuntu offers to install missing packages with `apt-get`. It refuses to run as root: `sudo` is used only for the udev rule and group. If `~/.local/bin` is not on your `PATH`, it prints the line to add.

## Install from a checkout

```sh
sudo apt install git python3 udev
git clone https://github.com/TraiNguyenVan/x11se-mouse-cli.git
cd x11se-mouse-cli
./install.sh
```

Running `install.sh` from a checkout uses the local files instead of downloading them. For the manual route, use `./bin/x11se-mouse --help` and install the udev rule directly.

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

To call `x11se-mouse` from anywhere without the installer, create a symlink from the checkout. Keep the checkout in place and use a shell with `~/.local/bin` on its PATH.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/bin/x11se-mouse" ~/.local/bin/x11se-mouse
```

## Command-line reference

Use these commands for scripts or one-off operations.

```sh
x11se-mouse devices
x11se-mouse status
x11se-mouse status --json
x11se-mouse set-dpi 800
x11se-mouse set-polling 500
x11se-mouse set-light-color '#ff0000'
x11se-mouse set-light-power off
```

From an uninstalled checkout, use `./bin/x11se-mouse`. If either stdin or stdout is redirected away from a terminal, running `x11se-mouse` without a command prints help to stderr and exits with status 2.

## Configuration and storage

Saved presets live in `$XDG_CONFIG_HOME/x11se-mouse/presets.json` (default `~/.config/x11se-mouse/presets.json`). Cached status lives in `$XDG_STATE_HOME/x11se-mouse/status.json` (default `~/.local/state/x11se-mouse/status.json`).

If the CLI is denied permission to open a default directory, or the directory fails an ownership or permission check, the CLI uses the private `~/.x11se-mouse` folder for the affected file. Explicit XDG paths must pass the checks. If you restore the default directory's permissions, it takes precedence again. To keep using presets you saved in the fallback folder, copy `presets.json` to the default config path.

## Remove

```sh
curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash -s -- --uninstall
```

Add `--purge` to delete saved presets and cached status too. The `x11se-mouse` group is left in place; remove it with `sudo groupdel x11se-mouse`.

To remove a manual checkout, delete the symlink and checkout. If you installed the USB rule, remove it and reconnect the cable or receiver after reloading udev.

```sh
sudo rm /etc/udev/rules.d/70-x11se-hidraw.rules
sudo udevadm control --reload-rules
```

## Development

```sh
python3 -m unittest discover -s tests -v
```

See [DEVELOPING.md](DEVELOPING.md) for protocol details. Licensed under the [MIT License](LICENSE).
