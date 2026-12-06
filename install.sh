#!/usr/bin/env bash
# Install, update, or remove the X11SE Mouse CLI.
#
#   curl -fsSL https://raw.githubusercontent.com/TraiNguyenVan/x11se-mouse-cli/main/install.sh | bash
#
# Options are passed after `bash -s --`:
#
#   curl -fsSL .../install.sh | bash -s -- --ref v0.1.0
#   curl -fsSL .../install.sh | bash -s -- --dry-run
#   curl -fsSL .../install.sh | bash -s -- --uninstall
#
# Run with --help for every option.
set -euo pipefail

REPO="TraiNguyenVan/x11se-mouse-cli"
DEFAULT_REF="main"

MODE="install"
REF="${X11SE_REF:-$DEFAULT_REF}"
DRY_RUN=0
WITH_UDEV=1
WITH_DEPS=1
ASSUME_YES=0
PURGE=0

if [[ -z ${HOME:-} ]]; then
  echo "error: HOME is not set" >&2
  exit 1
fi

APP_DIR="${X11SE_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/x11se-mouse-cli}"
BIN_DIR="${X11SE_BIN_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}"
STAGE_DIR=""
SRC_DIR=""
self_dir=""

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v -- "$1" >/dev/null 2>&1; }

usage() {
  cat <<'EOF'
Install the X11SE Mouse CLI for the current user.

Usage:
  install.sh [options]
  curl -fsSL <url>/install.sh | bash -s -- [options]

Options:
  --ref REF        branch, tag, or commit to install (default: main)
  --dir DIR        app directory (default: ~/.local/share/x11se-mouse-cli)
  --bin-dir DIR    where to link the command (default: ~/.local/bin)
  --no-udev        skip the USB udev rule and group setup
  --no-deps        do not offer to install missing apt packages
  --yes, -y        assume yes for prompts
  --dry-run, -n    print the plan without changing anything
  --uninstall      remove the symlink, app directory, and udev rule
  --purge          with --uninstall, also delete presets and cached state
  --help, -h       show this help

Environment:
  X11SE_REF, X11SE_DIR, X11SE_BIN_DIR can set the same values as the flags.
EOF
}

cleanup() {
  if [[ -n ${STAGE_DIR:-} ]]; then
    rm -rf -- "$STAGE_DIR"
  fi
}

trap cleanup EXIT

absolute_dir() {
  local path=$1
  if [[ $path != /* ]]; then
    path="$PWD/$path"
  fi
  while [[ $path == */ && $path != / ]]; do
    path=${path%/}
  done
  printf '%s\n' "$path"
}

ask() {
  local prompt=$1 reply
  if (( ASSUME_YES )); then
    return 0
  fi
  if [[ ! -r /dev/tty ]]; then
    return 1
  fi
  read -r -p "$prompt [Y/n] " reply </dev/tty || return 1
  [[ -z $reply || $reply == [Yy]* ]]
}

run() {
  if (( DRY_RUN )); then
    printf '+ %s\n' "$(printf '%q ' "$@")"
    return 0
  fi
  "$@" </dev/null
}

as_root() {
  if (( EUID == 0 )); then
    run "$@"
  else
    have sudo || die "sudo is required for system setup; re-run with --no-udev to skip it"
    run sudo "$@"
  fi
}

parse_args() {
  while (( $# )); do
    case "$1" in
      --ref)
        [[ $# -ge 2 ]] || die "--ref requires a value"
        REF=$2
        shift 2
        ;;
      --dir)
        [[ $# -ge 2 ]] || die "--dir requires a value"
        APP_DIR=$2
        shift 2
        ;;
      --bin-dir)
        [[ $# -ge 2 ]] || die "--bin-dir requires a value"
        BIN_DIR=$2
        shift 2
        ;;
      --no-udev)
        WITH_UDEV=0
        shift
        ;;
      --no-deps)
        WITH_DEPS=0
        shift
        ;;
      --yes|-y)
        ASSUME_YES=1
        shift
        ;;
      --dry-run|-n)
        DRY_RUN=1
        shift
        ;;
      --uninstall)
        MODE="uninstall"
        shift
        ;;
      --purge)
        MODE="uninstall"
        PURGE=1
        shift
        ;;
      --help|-h)
        usage
        exit 0
        ;;
      *)
        printf 'error: unknown option: %s\n\n' "$1" >&2
        usage >&2
        exit 1
        ;;
    esac
  done

  [[ -n $REF ]] || die "--ref cannot be empty"
  APP_DIR=$(absolute_dir "$APP_DIR")
  BIN_DIR=$(absolute_dir "$BIN_DIR")
  [[ $APP_DIR != / ]] || die "refusing to use / as the app directory"
  [[ $BIN_DIR != / ]] || die "refusing to use / as the bin directory"
  if [[ $APP_DIR == "$HOME" ]]; then
    die "--dir cannot be your home directory"
  fi
  case "$HOME/" in
    "$APP_DIR"/*) die "--dir cannot be your home directory or a parent of it" ;;
  esac
}

check_root() {
  if (( EUID == 0 )); then
    die "run this installer as your normal user, not root; it calls sudo only for the udev rule"
  fi
}

download() {
  local url=$1 dest=$2
  if have curl; then
    curl -fsSL --retry 3 --connect-timeout 15 -o "$dest" "$url"
  elif have wget; then
    wget -q -O "$dest" "$url"
  else
    return 1
  fi
}

fetch_source() {
  if [[ -n $self_dir && -x $self_dir/bin/x11se-mouse ]]; then
    SRC_DIR=$self_dir
    say "Using local checkout: $SRC_DIR"
    return 0
  fi

  have tar || die "tar is required to unpack the download"
  STAGE_DIR=$(mktemp -d -- "${TMPDIR:-/tmp}/x11se-mouse-install.XXXXXX")
  local archive="$STAGE_DIR/source.tar.gz"
  local url="https://codeload.github.com/$REPO/tar.gz/$REF"

  say "Downloading $REPO@$REF"
  if download "$url" "$archive"; then
    mkdir -p -- "$STAGE_DIR/src"
    tar -xzf "$archive" -C "$STAGE_DIR/src" --strip-components=1 \
      || die "could not extract the downloaded archive"
  else
    rm -f -- "$archive"
    have git || die "could not download $REPO@$REF; install curl, wget, or git"
    say "Download failed; trying git clone"
    git clone --quiet --depth 1 --branch "$REF" "https://github.com/$REPO.git" "$STAGE_DIR/src" \
      || die "could not download $REPO@$REF; check --ref '$REF' and your network"
  fi

  SRC_DIR=$STAGE_DIR/src
}

validate_source() {
  local required
  for required in bin/x11se-mouse x11se_mouse.py hid_discovery.py model_catalog.py \
                  scripts/install-udev-rule.sh udev/70-x11se-hidraw.rules; do
    [[ -e $SRC_DIR/$required ]] || die "downloaded source is missing $required"
  done
  if [[ $APP_DIR == "$SRC_DIR" || $APP_DIR == "$SRC_DIR"/* ]]; then
    die "the app directory cannot be inside the source tree ($SRC_DIR)"
  fi
  case "$SRC_DIR/" in
    "$APP_DIR"/*) die "the app directory cannot contain the source tree ($SRC_DIR)" ;;
  esac
}

check_python() {
  have python3 || die "python3 is required (Debian: sudo apt install python3)"
  if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    die "python3 3.10 or newer is required, found $(python3 -V 2>&1)"
  fi
}

install_dependencies() {
  local packages=()
  have python3 || packages+=(python3)
  have udevadm || packages+=(udev)
  have bluetoothctl || packages+=(bluez)
  (( ${#packages[@]} )) || return 0

  say "Missing packages: ${packages[*]}"
  if (( ! WITH_DEPS )); then
    warn "skipping dependency installation (--no-deps); install manually: sudo apt-get install -y ${packages[*]}"
    return 0
  fi
  if ! have apt-get; then
    warn "install these with your package manager: ${packages[*]}"
    return 0
  fi
  if ! ask "Install these packages now with apt-get?"; then
    say "Install later: sudo apt-get install -y ${packages[*]}"
    return 0
  fi

  if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${packages[@]}"; then
    warn "package installation failed; install manually: sudo apt-get install -y ${packages[*]}"
  fi
}

install_tree() {
  local parent stage old
  parent=$(dirname -- "$APP_DIR")
  mkdir -p -- "$parent"
  stage="$parent/.$(basename -- "$APP_DIR").new.$$"
  old="$parent/.$(basename -- "$APP_DIR").old.$$"

  rm -rf -- "$stage" "$old"
  mkdir -p -- "$stage"
  cp -a -- "$SRC_DIR"/. "$stage"/
  rm -rf -- "$stage/.git" "$stage/.github"
  find "$stage" -type d -name __pycache__ -prune -exec rm -rf -- {} + 2>/dev/null || true
  chmod 755 -- "$stage" "$stage/bin" "$stage/bin/x11se-mouse" "$stage/scripts/install-udev-rule.sh"

  if [[ -e $APP_DIR || -L $APP_DIR ]]; then
    mv -- "$APP_DIR" "$old"
  fi
  if ! mv -- "$stage" "$APP_DIR"; then
    if [[ -e $old ]]; then
      mv -- "$old" "$APP_DIR"
    fi
    die "could not move the new install into $APP_DIR"
  fi
  rm -rf -- "$old"
}

link_command() {
  local link="$BIN_DIR/x11se-mouse"
  mkdir -p -- "$BIN_DIR"
  if [[ -e $link && ! -L $link ]]; then
    die "$link exists and is not a symlink; remove it or pass --bin-dir"
  fi
  ln -sfn -- "$APP_DIR/bin/x11se-mouse" "$link"
}

setup_udev() {
  if (( ! WITH_UDEV )); then
    say "Skipped the USB udev rule (--no-udev). Bluetooth works without it."
    return 0
  fi
  if ! have udevadm; then
    warn "udevadm is not available; skipping the USB udev rule"
    return 0
  fi
  if ! ask "Install the USB udev rule and add $(id -un) to the x11se-mouse group?"; then
    say "Run later: sudo $APP_DIR/scripts/install-udev-rule.sh && sudo usermod -aG x11se-mouse $(id -un)"
    return 0
  fi

  as_root bash "$APP_DIR/scripts/install-udev-rule.sh"
  as_root usermod -aG x11se-mouse "$(id -un)"
  say "USB access is ready for local sessions. Log out and back in for SSH or headless use."
}

print_summary() {
  say ""
  say "Installed X11SE Mouse CLI ($REF) in $APP_DIR"
  say "Command: $BIN_DIR/x11se-mouse"

  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
      say ""
      warn "$BIN_DIR is not on PATH; add this to ~/.profile and reopen your shell:"
      say "  export PATH=\"$BIN_DIR:\$PATH\""
      say "Until then, run: $BIN_DIR/x11se-mouse devices"
      ;;
  esac

  say ""
  say "Next steps:"
  say "  x11se-mouse devices"
  say "  x11se-mouse status"
  say "  x11se-mouse set-dpi 800"
  if (( WITH_UDEV )); then
    say ""
    say "Reconnect the USB cable or 2.4 GHz receiver for the udev rule to apply."
  fi
  say ""
  say "Update by re-running the same install command. Remove with --uninstall."
}

remove_udev_rules() {
  local rule removed=0
  for rule in /etc/udev/rules.d/70-x11se-hidraw.rules /etc/udev/rules.d/99-x11se-hidraw.rules; do
    [[ -e $rule ]] || continue
    if as_root rm -f -- "$rule"; then
      removed=1
    else
      warn "could not remove $rule"
    fi
  done
  if (( removed )) && have udevadm; then
    as_root udevadm control --reload-rules || warn "could not reload udev rules"
  fi
}

uninstall() {
  local link="$BIN_DIR/x11se-mouse" target
  say "Removing X11SE Mouse CLI"

  if [[ -L $link ]]; then
    target=$(readlink -f -- "$link" 2>/dev/null || true)
    case "$target" in
      "$APP_DIR"|"$APP_DIR"/*)
        rm -f -- "$link"
        say "Removed $link"
        ;;
      *)
        warn "leaving $link in place; it does not point into $APP_DIR"
        ;;
    esac
  elif [[ -e $link ]]; then
    warn "leaving $link in place; it is not a symlink"
  fi

  if [[ -d $APP_DIR ]]; then
    if [[ -f $APP_DIR/bin/x11se-mouse ]]; then
      rm -rf -- "$APP_DIR"
      say "Removed $APP_DIR"
    else
      warn "not removing $APP_DIR; it does not look like an X11SE install"
    fi
  fi

  if (( WITH_UDEV )); then
    remove_udev_rules
    say "The x11se-mouse group is left in place; remove it with: sudo groupdel x11se-mouse"
  fi

  if (( PURGE )); then
    rm -rf -- "${XDG_CONFIG_HOME:-$HOME/.config}/x11se-mouse" \
              "${XDG_STATE_HOME:-$HOME/.local/state}/x11se-mouse" \
              "$HOME/.x11se-mouse"
    say "Removed presets and cached state"
  else
    say "Presets in ${XDG_CONFIG_HOME:-$HOME/.config}/x11se-mouse were kept; use --purge to delete them."
  fi

  if (( WITH_UDEV )); then
    say "Reconnect the USB cable or 2.4 GHz receiver so udev drops the old access rule."
  fi
}

dry_run_plan() {
  say "Dry run: no changes will be made."
  say ""

  if [[ $MODE == uninstall ]]; then
    say "Would remove the $BIN_DIR/x11se-mouse symlink if it points into $APP_DIR"
    say "Would remove $APP_DIR"
    if (( WITH_UDEV )); then
      say "Would remove /etc/udev/rules.d/70-x11se-hidraw.rules with sudo and reload udev"
      say "Would leave the x11se-mouse group in place"
    fi
    if (( PURGE )); then
      say "Would also remove presets and cached state"
    else
      say "Would keep presets and cached state (use --purge to delete them)"
    fi
    return 0
  fi

  say "Repository: $REPO"
  say "Ref: $REF"
  if [[ -n $self_dir && -x $self_dir/bin/x11se-mouse ]]; then
    say "Source: local checkout at $self_dir"
  else
    say "Download: https://codeload.github.com/$REPO/tar.gz/$REF"
  fi
  say "App directory: $APP_DIR"
  say "Command symlink: $BIN_DIR/x11se-mouse -> $APP_DIR/bin/x11se-mouse"
  say "Dependencies: check python3 3.10+, udevadm, bluetoothctl"
  if (( WITH_UDEV )); then
    say "udev: sudo bash $APP_DIR/scripts/install-udev-rule.sh"
    say "Group: sudo usermod -aG x11se-mouse $(id -un)"
  else
    say "udev: skipped (--no-udev)"
  fi
  say ""
  say "Re-run without --dry-run to apply."
}

main() {
  parse_args "$@"

  if [[ -n ${BASH_SOURCE[0]:-} && -f ${BASH_SOURCE[0]:-} ]]; then
    self_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  fi

  if (( DRY_RUN )); then
    dry_run_plan
    return 0
  fi

  check_root

  if [[ $MODE == uninstall ]]; then
    uninstall
    return 0
  fi

  fetch_source
  validate_source
  install_dependencies
  check_python
  install_tree
  link_command
  setup_udev
  print_summary
}

main "$@"
