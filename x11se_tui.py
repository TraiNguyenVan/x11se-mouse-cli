"""Curses dashboard for the X11SE mouse.

The TUI is presentation and orchestration only: every device operation is
delegated to a backend supplied by the CLI, so writes keep the existing
transport routing, protocol lock, and readback verification.
"""
from __future__ import annotations

import curses
import json
import locale
import queue
import textwrap
import threading
import time
from collections.abc import Mapping
from typing import Any, Protocol

import x11se_mouse as mouse

LOG_LIMIT = 200
MIN_WIDTH = 60
MIN_HEIGHT = 20

TRANSPORT_LABELS = {
    "receiver": "2.4 GHz receiver",
    "wired": "USB cable",
    "bluetooth": "Bluetooth",
}

# (shortcut, menu label, one-line description)
MENU_ITEMS = (
    ("d", "DPI", "Choose a verified DPI value or type a custom one"),
    ("p", "Polling", "Set the polling rate"),
    ("c", "Color", "Set the LED color"),
    ("o", "LED", "Toggle the LED on or off"),
    ("a", "Presets", "Apply a saved DPI preset"),
    ("v", "Devices", "Show detected devices and capabilities"),
    ("r", "Refresh", "Read the current status now"),
    ("?", "Help", "Show the key guide"),
    ("q", "Quit", "Close the dashboard"),
)

PALETTE = (
    ("1", "red", "#ff0000"),
    ("2", "green", "#00ff00"),
    ("3", "blue", "#0000ff"),
    ("4", "white", "#ffffff"),
    ("5", "cyan", "#00ffff"),
    ("6", "magenta", "#ff00ff"),
    ("7", "yellow", "#ffff00"),
    ("8", "orange", "#ff8000"),
)

HELP_LINES = [
    " Arrows/Tab move, Shift+Tab goes back, Enter selects",
    " Esc closes a dialog, q quits",
    "",
    " d  Set DPI: choose a verified preset or type a custom value",
    " p  Set polling rate: 125 / 250 / 500 / 1000 Hz",
    " c  Set LED color: quick palette or #RRGGBB",
    " o  Toggle LED on/off",
    " a  Apply one of the seven saved DPI presets",
    " v  Show detected devices and model capabilities",
    " r  Refresh status now (no periodic refresh)",
    "",
    " Safety: every change is verified by reading the setting back from the mouse.",
    " USB: lighting unavailable.  Bluetooth: polling is fixed at about 125 Hz.",
    "",
    " Press any key to close",
]


class ActionError(RuntimeError):
    """A CLI action returned a structured failure payload."""

    def __init__(self, payload: dict[str, Any] | None):
        self.payload = dict(payload or {})
        super().__init__(str(self.payload.get("error") or "operation failed"))


class Backend(Protocol):
    """Device operations supplied by ``bin/x11se-mouse``."""

    def capabilities(self) -> dict[str, Any]: ...

    def devices(self) -> dict[str, Any]: ...

    def status(self) -> dict[str, Any]: ...

    def lighting(self) -> dict[str, Any]: ...

    def presets(self) -> list[int] | None: ...

    def set_dpi(self, value: int) -> dict[str, Any]: ...

    def set_polling(self, value: int) -> dict[str, Any]: ...

    def set_light_color(self, value: str) -> dict[str, Any]: ...

    def set_light_power(self, value: str) -> dict[str, Any]: ...


def battery_bar(level: int | None) -> str:
    if not isinstance(level, int):
        return "[----------]"
    level = max(0, min(100, level))
    filled = max(0, min(10, round(level / 10)))
    return "[" + "#" * filled + "-" * (10 - filled) + "]"


def dpi_candidates(capabilities: Mapping[str, Any] | None, status: dict[str, Any] | None) -> list[int]:
    values: list[int] = []
    for source in (capabilities or {}).get("defaultPresets") or []:
        if isinstance(source, int):
            values.append(source)
    for source in (capabilities or {}).get("verifiedDpi") or []:
        if isinstance(source, int):
            values.append(source)
    for source in (status or {}).get("stages") or []:
        if isinstance(source, int):
            values.append(source)
    return sorted(set(values))


def parse_custom_dpi(text: str) -> tuple[int | None, str | None]:
    try:
        value = int(str(text).strip())
    except ValueError:
        return None, "Enter a whole number"
    if not 50 <= value <= 22000:
        return None, "DPI must be from 50 to 22000"
    try:
        encoded = mouse.encode_dpi(value)
    except ValueError as error:
        return None, str(error)
    actual = mouse.decode_dpi_value(*encoded)
    if actual != value:
        nearest = actual if isinstance(actual, int) else "unknown"
        return None, f"{value} DPI is not representable; nearest supported is {nearest}"
    return value, None


def normalize_color(text: str) -> tuple[str | None, str | None]:
    value = str(text).strip().lower()
    if not value:
        return None, "Enter a color"
    if not value.startswith("#"):
        value = "#" + value
    if len(value) != 7 or any(character not in "0123456789abcdef" for character in value[1:]):
        return None, "Use #RRGGBB"
    return value, None


def active_device_path(devices: dict[str, Any] | None, transport: str | None) -> str | None:
    if not devices or not transport:
        return None
    for item in devices.get("devices") or []:
        if item.get("transport") == transport:
            return item.get("device")
    return None


def _dpi_text(status: dict[str, Any]) -> str:
    dpi = status.get("dpi")
    if dpi is None:
        return "--"
    stage = status.get("stage")
    return f"{dpi} DPI" + (f" (stage {stage} of 8)" if stage else "")


def _polling_text(status: dict[str, Any]) -> str:
    if status.get("transport") == "bluetooth":
        return "fixed ~125 Hz"
    polling = status.get("polling")
    return "--" if polling is None else f"{polling} Hz"


def _lighting_text(lighting: dict[str, Any] | None, transport: str | None) -> str:
    if transport == "wired":
        return "unsupported over USB"
    if not lighting:
        return "--"
    color = lighting.get("color")
    power = lighting.get("power")
    if not color and not power:
        return "unavailable"
    return f"{color or '--'}  -  {power or 'unknown'}"


def _stage_text(status: dict[str, Any]) -> str:
    stages = status.get("stages") or []
    active = status.get("stage")
    if not stages:
        return "--"
    rendered = []
    for index, value in enumerate(stages):
        label = "--" if value is None else str(value)
        rendered.append(f"[{label}]" if index + 1 == active else label)
    return "  ".join(rendered)


def _preset_text(presets: list[int] | None) -> str:
    if not presets:
        return "none saved (use the save-presets command)"
    return "  ".join(str(value) for value in presets)


def _render_rows(rows: list[tuple[str, str, str, str]], width: int) -> list[str]:
    lines: list[str] = []
    for label, value, label2, value2 in rows:
        if label2:
            left = f"{label:<13}{value}"
            left_width = min(47, max(24, width // 2))
            lines.append(f"{left[:left_width]:<{left_width}}{label2:<12}{value2}"[:width])
            continue
        if not label and not value:
            lines.append("")
            continue
        prefix = f"{label:<13}" if label else " " * 13
        wrapped = textwrap.wrap(str(value), width=max(1, width - len(prefix))) or [""]
        lines.append(prefix + wrapped[0])
        for chunk in wrapped[1:]:
            lines.append(" " * len(prefix) + chunk)
    return lines


def error_hint(payload: dict[str, Any] | None) -> str | None:
    code = (payload or {}).get("errorCode")
    if not isinstance(code, str):
        return None
    return {
        "mouse_not_found": "Check the receiver/cable, the udev rule, and session or group access.",
        "permission_denied": "Install the udev rule or join the x11se-mouse group, then log in again.",
        "lighting_unsupported_transport": "LED control is not verified over USB.",
        "bluetooth_polling_unsupported": "Polling rate is fixed by the Bluetooth connection (~125 Hz).",
    }.get(code)


def format_status_lines(status: dict[str, Any] | None, lighting: dict[str, Any] | None = None,
                        presets: list[int] | None = None, device_path: str | None = None,
                        width: int = 90) -> list[str]:
    """Render the status panel as plain text rows (no box or colours)."""
    if status is None:
        rows: list[tuple[str, str, str, str]] = [
            ("Connection", "Detecting...", "", ""),
            ("Hint", "Looking for a receiver, USB cable, or Bluetooth link.", "", ""),
        ]
        return _render_rows(rows, width)
    if not status.get("connected"):
        rows = [
            ("Connection", "Not found", "", ""),
            ("Error", status.get("error") or "receiver not found", "", ""),
        ]
        if status.get("errorCode"):
            rows.append(("Error code", str(status["errorCode"]), "", ""))
        if status.get("operation"):
            rows.append(("Operation", str(status["operation"]), "", ""))
        hint = error_hint(status)
        if hint:
            rows.extend([("", "", "", ""), ("Hint", hint, "", "")])
        return _render_rows(rows, width)

    transport = status.get("transport") or "receiver"
    battery = status.get("battery")
    battery_text = "--" if battery is None else f"{battery}% ({status.get('chargeState') or 'status unknown'})"
    rows = [
        ("Connection", "Connected", "Battery", battery_text),
        ("Transport", TRANSPORT_LABELS.get(transport, transport), "Level", battery_bar(battery)),
        ("Device", device_path or "--", "", ""),
        ("DPI", _dpi_text(status), "Polling", _polling_text(status)),
        ("Lighting", _lighting_text(lighting, transport), "", ""),
        ("", "", "", ""),
        ("Stages", _stage_text(status), "", ""),
        ("Presets", _preset_text(presets), "", ""),
    ]
    return _render_rows(rows, width)


def _warning_text(warning: Any) -> str:
    if not isinstance(warning, dict):
        return str(warning)
    parts = [str(warning.get("code") or "warning")]
    if warning.get("operation"):
        parts.append(f"during {warning['operation']}")
    if warning.get("resolution"):
        parts.append(str(warning["resolution"]))
    elif warning.get("error"):
        parts.append(str(warning["error"]))
    return " - ".join(parts)


def _wrap_lines(lines: list[str], width: int) -> list[str]:
    wrapped: list[str] = []
    for line in lines:
        if not line:
            wrapped.append("")
            continue
        wrapped.extend(textwrap.wrap(line, width=max(1, width)) or [""])
    return wrapped


def _error_text(error: BaseException | None) -> str:
    if error is None:
        return "unknown error"
    if isinstance(error, ActionError):
        payload = error.payload
        code = payload.get("errorCode")
        text = str(payload.get("error") or error)
        return f"{text} [{code}]" if code else text
    return f"{type(error).__name__}: {error}"


class App:
    """Curses application; only the main thread may touch curses."""

    def __init__(self, backend: Backend):
        self.backend = backend
        self.status: dict[str, Any] | None = None
        self.lighting: dict[str, Any] | None = None
        self.presets: list[int] | None = None
        self.devices: dict[str, Any] | None = None
        self.capabilities: Mapping[str, Any] | None = None
        self.logs: list[tuple[str, str, str]] = []
        self.logged_warnings: set[str] = set()
        self.modal: dict[str, Any] | None = None
        self.results: queue.Queue[tuple[str, Any, BaseException | None]] = queue.Queue()
        self.busy = False
        self.busy_label = ""
        self.quit_requested = False
        self.quit_logged = False
        self.focus = 0
        self.status_time: str | None = None
        self.stdscr: Any = None
        self.box = {"tl": "┌", "tr": "┐", "bl": "└", "br": "┘", "h": "─", "v": "│"}
        self.attr_normal = 0
        self.attr_header = 0
        self.attr_selected = curses.A_REVERSE
        self.attr_border = 0
        self.attr_title = 0
        self.attr_ok = 0
        self.attr_warn = 0
        self.attr_error = 0
        self.attr_dim = 0

    # ---------------------------------------------------------------- lifecycle

    def run(self) -> int:
        try:
            locale.setlocale(locale.LC_ALL, "")
        except locale.Error:
            pass
        try:
            "┌┐└┘─│".encode(locale.getpreferredencoding(False) or "utf-8")
        except (UnicodeEncodeError, LookupError):
            self.box = {"tl": "+", "tr": "+", "bl": "+", "br": "+", "h": "-", "v": "|"}
        return curses.wrapper(self._run)

    def _run(self, stdscr: Any) -> int:
        self.stdscr = stdscr
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        stdscr.timeout(100)
        self._init_colors()
        self._log("info", "Starting X11SE dashboard")
        self._submit("bootstrap", self._bootstrap_job)
        while True:
            self._drain_results()
            if self.quit_requested and not self.busy:
                break
            self._draw()
            key = stdscr.getch()
            if key == -1:
                continue
            self._handle_key(key)
        return 0

    def _init_colors(self) -> None:
        if not curses.has_colors():
            return
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)
            curses.init_pair(2, curses.COLOR_GREEN, -1)
            curses.init_pair(3, curses.COLOR_YELLOW, -1)
            curses.init_pair(4, curses.COLOR_RED, -1)
            curses.init_pair(5, curses.COLOR_CYAN, -1)
        except curses.error:
            return
        self.attr_header = curses.color_pair(1) | curses.A_BOLD
        self.attr_ok = curses.color_pair(2)
        self.attr_warn = curses.color_pair(3)
        self.attr_error = curses.color_pair(4)
        self.attr_border = curses.color_pair(5)
        self.attr_title = curses.color_pair(5) | curses.A_BOLD
        self.attr_dim = curses.A_DIM

    # ------------------------------------------------------------------ workers

    def _submit(self, label: str, work) -> bool:
        if self.busy:
            self._log("warn", f"Busy: {self.busy_label}; wait for it to finish")
            return False
        self.busy = True
        self.busy_label = label

        def runner() -> None:
            try:
                result = work()
            except BaseException as error:  # noqa: BLE001 - reported in the TUI log
                self.results.put((label, None, error))
            else:
                self.results.put((label, result, None))

        threading.Thread(target=runner, daemon=True, name="x11se-tui-worker").start()
        return True

    def _drain_results(self) -> None:
        while True:
            try:
                label, result, error = self.results.get_nowait()
            except queue.Empty:
                return
            self.busy = False
            self.busy_label = ""
            if error is not None:
                self._log("error", f"{label} failed: {_error_text(error)}")
                continue
            self._handle_result(label, result)

    def _bootstrap_job(self) -> dict[str, Any]:
        result: dict[str, Any] = {"errors": []}
        for key, callback in (("capabilities", self.backend.capabilities),
                              ("devices", self.backend.devices),
                              ("presets", self.backend.presets)):
            try:
                result[key] = callback()
            except BaseException as error:  # noqa: BLE001 - partial bootstrap is fine
                result["errors"].append((key, error))
        try:
            status = self.backend.status()
        except BaseException as error:  # noqa: BLE001
            result["status_error"] = error
        else:
            result["status"] = status
            if status.get("connected") and status.get("transport") != "wired":
                try:
                    result["lighting"] = self.backend.lighting()
                except BaseException as error:  # noqa: BLE001
                    result["lighting_error"] = error
        return result

    def _refresh_job(self) -> dict[str, Any]:
        status = self.backend.status()
        result: dict[str, Any] = {"status": status}
        if status.get("connected") and status.get("transport") != "wired":
            try:
                result["lighting"] = self.backend.lighting()
            except BaseException as error:  # noqa: BLE001
                result["lighting_error"] = error
        try:
            result["devices"] = self.backend.devices()
        except BaseException as error:  # noqa: BLE001 - keep the status refresh useful
            result["devices_error"] = error
        return result

    def _refresh(self, auto: bool) -> None:
        label = "refresh:auto" if auto else "refresh:manual"
        self._submit(label, self._refresh_job)

    # ------------------------------------------------------------- result routing

    def _handle_result(self, label: str, result: Any) -> None:
        if label == "bootstrap":
            self._handle_bootstrap(result)
        elif label.startswith("refresh:"):
            self._handle_refresh(result, manual=label.endswith("manual"))
        elif label == "dpi":
            self._log("success", result.get("message") or f"Active DPI set to {result.get('dpi')} (verified)")
            self._log_warnings(result.get("warnings"))
            if not self.quit_requested:
                self._refresh(auto=True)
        elif label == "polling":
            self._log("success", result.get("message") or f"Polling rate set to {result.get('polling')} Hz (verified)")
            self._log_warnings(result.get("warnings"))
            if not self.quit_requested:
                self._refresh(auto=True)
        elif label == "light-color":
            self._remember_lighting(result)
            self._log("success", f"LED color set to {result.get('color')} (verified)")
            self._log_warnings(result.get("warnings"))
        elif label == "light-power":
            self._remember_lighting(result)
            self._log("success", f"LED power set to {result.get('power')} (verified)")
            self._log_warnings(result.get("warnings"))

    def _handle_bootstrap(self, result: dict[str, Any]) -> None:
        for key in ("capabilities", "devices", "presets"):
            if key in result:
                setattr(self, key, result[key])
        for key, error in result.get("errors") or []:
            self._log("error", f"Could not load {key}: {_error_text(error)}")
        if "status" in result:
            status = result["status"]
            self._apply_status(status)
            if status.get("connected"):
                transport = status.get("transport") or "receiver"
                self._log("success", f"Connected over {TRANSPORT_LABELS.get(transport, transport)}")
            else:
                code = status.get("errorCode") or status.get("error") or "device not found"
                self._log("warn", f"Not connected: {code}")
        else:
            self._log("error", f"Status failed: {_error_text(result.get('status_error'))}")
        if result.get("lighting") is not None:
            self.lighting = result["lighting"]
        if result.get("lighting_error") is not None:
            self._log_warning_once("lighting", f"Lighting unavailable: {_error_text(result['lighting_error'])}")
        if self.presets:
            self._log("info", f"Loaded {len(self.presets)} saved DPI presets")

    def _handle_refresh(self, result: dict[str, Any], manual: bool) -> None:
        old = self.status or {}
        status = result.get("status") or {}
        self._apply_status(status)
        if result.get("lighting") is not None:
            self.lighting = result["lighting"]
        if result.get("lighting_error") is not None:
            self._log_warning_once("lighting", f"Lighting unavailable: {_error_text(result['lighting_error'])}")
        self.devices = result.get("devices", self.devices)
        if result.get("devices_error") is not None:
            self._log_warning_once("devices", f"Could not refresh devices: {_error_text(result['devices_error'])}")

        changes = []
        if old.get("connected") != status.get("connected"):
            changes.append("connected" if status.get("connected") else "disconnected")
        for key in ("battery", "dpi", "polling"):
            if old.get(key) != status.get(key) and status.get(key) is not None:
                changes.append(f"{key} {status[key]}")
        if manual:
            message = "Status refreshed"
            if changes:
                message += " - " + ", ".join(changes)
            self._log("info", message)
        elif changes:
            self._log("info", "Changed: " + ", ".join(changes))

    def _apply_status(self, status: dict[str, Any]) -> None:
        self.status = status
        self.status_time = time.strftime("%H:%M:%S")
        self._log_warnings(status.get("warnings"))

    def _remember_lighting(self, payload: dict[str, Any]) -> None:
        self.lighting = dict(self.lighting or {})
        if payload.get("color"):
            self.lighting["color"] = payload["color"]
        if payload.get("power"):
            self.lighting["power"] = payload["power"]

    def _log_warnings(self, warnings: Any) -> None:
        for warning in warnings or []:
            key = json.dumps(warning, sort_keys=True, default=str)
            if key in self.logged_warnings:
                continue
            self.logged_warnings.add(key)
            self._log("warn", _warning_text(warning))

    def _log_warning_once(self, key: str, message: str) -> None:
        marker = "once:" + key
        if marker in self.logged_warnings:
            return
        self.logged_warnings.add(marker)
        self._log("warn", message)

    def _log(self, level: str, message: str) -> None:
        self.logs.append((time.strftime("%H:%M:%S"), level, str(message)))
        if len(self.logs) > LOG_LIMIT:
            del self.logs[:len(self.logs) - LOG_LIMIT]

    def _request_quit(self) -> None:
        self.quit_requested = True
        if self.busy and not self.quit_logged:
            self.quit_logged = True
            self._log("warn", "Waiting for the current verified operation to finish")

    # --------------------------------------------------------------- key routing

    def _handle_key(self, key: int) -> None:
        if self.modal is not None:
            self._handle_modal_key(key)
            return
        if key == 3:
            self._request_quit()
            return
        if key in (curses.KEY_LEFT, curses.KEY_UP, curses.KEY_BTAB):
            self.focus = (self.focus - 1) % len(MENU_ITEMS)
            return
        if key in (curses.KEY_RIGHT, curses.KEY_DOWN, 9):
            self.focus = (self.focus + 1) % len(MENU_ITEMS)
            return
        if key in (10, 13, curses.KEY_ENTER, 32):
            self._dispatch_action(MENU_ITEMS[self.focus][0])
            return
        if 0 <= key < 128:
            shortcut = chr(key)
            for index, (item_key, _, _) in enumerate(MENU_ITEMS):
                if shortcut == item_key:
                    self.focus = index
                    self._dispatch_action(item_key)
                    return

    def _dispatch_action(self, action: str) -> None:
        if action == "q":
            self._request_quit()
        elif action == "?":
            self._open_message("Help", HELP_LINES)
        elif action == "r":
            self._refresh(auto=False)
        elif action == "d":
            self._open_dpi()
        elif action == "p":
            self._open_polling()
        elif action == "c":
            self._open_color()
        elif action == "o":
            self._toggle_lighting()
        elif action == "a":
            self._open_presets()
        elif action == "v":
            self._open_devices()

    def _handle_modal_key(self, key: int) -> None:
        modal = self.modal
        if modal is None:
            return
        if key == 27:
            self.modal = None
            return
        kind = modal["kind"]
        if kind == "message":
            self.modal = None
            return
        if kind == "list":
            items = modal["items"]
            if key in (curses.KEY_UP, curses.KEY_LEFT, ord("k"), curses.KEY_BTAB):
                modal["index"] = max(0, modal["index"] - 1)
            elif key in (curses.KEY_DOWN, curses.KEY_RIGHT, ord("j"), 9):
                modal["index"] = min(len(items) - 1, modal["index"] + 1)
            elif key == curses.KEY_PPAGE:
                modal["index"] = max(0, modal["index"] - 10)
            elif key == curses.KEY_NPAGE:
                modal["index"] = min(len(items) - 1, modal["index"] + 10)
            elif key == curses.KEY_HOME:
                modal["index"] = 0
            elif key == curses.KEY_END:
                modal["index"] = len(items) - 1
            elif key in (10, 13, curses.KEY_ENTER):
                self._apply_modal_selection()
            elif modal.get("action") == "dpi" and key == ord("t"):
                self._open_custom_dpi()
            return
        if kind == "custom_dpi":
            if key in (curses.KEY_BACKSPACE, 127, 8):
                modal["text"] = modal["text"][:-1]
                modal["error"] = ""
            elif key in (10, 13, curses.KEY_ENTER):
                self._apply_custom_dpi()
            elif 32 <= key < 127 and chr(key).isdigit() and len(modal["text"]) < 6:
                modal["text"] += chr(key)
                modal["error"] = ""
            return
        if kind == "color":
            if key in (curses.KEY_BACKSPACE, 127, 8):
                modal["text"] = modal["text"][:-1]
                modal["error"] = ""
            elif key in (10, 13, curses.KEY_ENTER):
                self._apply_color(modal["text"])
            elif ord("1") <= key <= ord("8") and modal["text"] in ("", modal.get("initial")):
                self._apply_color(PALETTE[key - ord("1")][2])
            elif 32 <= key < 127:
                character = chr(key)
                if character == "#":
                    modal["text"] = "#"
                    modal["error"] = ""
                elif character.lower() in "0123456789abcdef" and len(modal["text"]) < 7:
                    modal["text"] += character
                    modal["error"] = ""
            return

    # -------------------------------------------------------------- modal opening

    def _open_message(self, title: str, lines: list[str]) -> None:
        self.modal = {"kind": "message", "title": title, "lines": lines}

    def _open_dpi(self) -> None:
        candidates = dpi_candidates(self.capabilities, self.status)
        if not candidates:
            self._open_message("Set DPI", ["No DPI candidates are available.", "", "Refresh the status and try again."])
            return
        current = (self.status or {}).get("dpi")
        index = candidates.index(current) if current in candidates else 0
        stage = (self.status or {}).get("stage")
        info = f"Active stage {stage or '?'} of 8 - current {current if current is not None else '--'}"
        self.modal = {
            "kind": "list", "action": "dpi", "title": "Set DPI",
            "items": candidates, "labels": [str(value) for value in candidates],
            "index": index, "current": current, "info": info, "offset": 0,
            "hint": "Enter apply - Esc cancel - t type a custom DPI - j/k move",
        }

    def _open_custom_dpi(self) -> None:
        self.modal = {
            "kind": "custom_dpi", "title": "Custom DPI",
            "text": "", "error": "",
        }

    def _open_polling(self) -> None:
        if (self.status or {}).get("transport") == "bluetooth":
            self._open_message("Polling rate", [
                "Polling rate is fixed by the Bluetooth connection (~125 Hz).",
                "",
                "This setting is not writable over Bluetooth.",
            ])
            return
        items = sorted(mouse.POLLING_CODES)
        current = (self.status or {}).get("polling")
        index = items.index(current) if current in items else 0
        self.modal = {
            "kind": "list", "action": "polling", "title": "Polling rate",
            "items": items, "labels": [f"{value} Hz" for value in items],
            "index": index, "current": current,
            "info": f"Current: {current if current is not None else '--'}",
            "offset": 0, "hint": "Enter apply - Esc cancel - j/k move",
        }

    def _open_color(self) -> None:
        if (self.status or {}).get("transport") == "wired":
            self._open_message("LED color", [
                "LED control is not verified over the USB cable.",
                "",
                "Use the 2.4 GHz receiver or Bluetooth for lighting.",
            ])
            return
        current = self.lighting or {}
        text = current.get("color") or "#00ff00"
        self.modal = {
            "kind": "color", "title": "LED color",
            "text": text, "initial": text, "error": "",
        }

    def _open_presets(self) -> None:
        if not self.presets:
            self._open_message("Apply saved preset", [
                "No saved DPI presets were found.",
                "",
                "Save presets with:",
                "  x11se-mouse save-presets '[400,800,1600,2400,3200,5000,22000]'",
            ])
            return
        current = (self.status or {}).get("dpi")
        index = self.presets.index(current) if current in self.presets else 0
        self.modal = {
            "kind": "list", "action": "preset", "title": "Apply saved preset",
            "items": list(self.presets), "labels": [str(value) for value in self.presets],
            "index": index, "current": current,
            "info": "Saved in $XDG_CONFIG_HOME/x11se-mouse/presets.json",
            "offset": 0, "hint": "Enter apply to active stage - Esc cancel - j/k move",
        }

    def _open_devices(self) -> None:
        self._open_message("Devices & capabilities", self._device_lines())

    def _device_lines(self) -> list[str]:
        lines = ["Detected"]
        devices = (self.devices or {}).get("devices") or []
        if not devices:
            lines.append("  no devices detected")
        for item in devices:
            transport = item.get("transport", "?")
            device = item.get("device") or "--"
            supported = "supported" if item.get("supported") else "unsupported"
            lines.append(f"  {transport:<12} {device:<18} {supported}")
        for error in (self.devices or {}).get("discovery_errors") or []:
            lines.append(f"  discovery error: {error}")
        model = self.capabilities or {}
        polling = ", ".join(str(value) for value in model.get("pollingRates") or []) or "--"
        presets = ", ".join(str(value) for value in model.get("defaultPresets") or []) or "--"
        controls = ", ".join(model.get("controls") or []) or "--"
        lines += [
            "",
            f" Model            {model.get('name') or '--'}",
            f" Controls         {controls}",
            f" Polling rates    {polling} Hz",
            f" DPI presets      {presets}",
            f" Stage count      {model.get('stageCount') or '--'}",
            f" Max reported     {model.get('maxReportedDpi') or '--'} DPI",
            "",
            " Press any key to close",
        ]
        return lines

    # ------------------------------------------------------------- modal actions

    def _apply_modal_selection(self) -> None:
        if not self.modal:
            return
        modal = self.modal
        value = modal["items"][modal["index"]]
        if modal["action"] in ("dpi", "preset"):
            self._run_action("dpi", lambda: self.backend.set_dpi(value))
        elif modal["action"] == "polling":
            self._run_action("polling", lambda: self.backend.set_polling(value))

    def _apply_custom_dpi(self) -> None:
        if not self.modal:
            return
        value, error = parse_custom_dpi(self.modal.get("text", ""))
        if value is None:
            self.modal["error"] = error
            return
        self._run_action("dpi", lambda: self.backend.set_dpi(value))

    def _apply_color(self, text: str) -> None:
        value, error = normalize_color(text)
        if value is None:
            if self.modal is not None:
                self.modal["error"] = error
            return
        self._run_action("light-color", lambda: self.backend.set_light_color(value))

    def _toggle_lighting(self) -> None:
        if (self.status or {}).get("transport") == "wired":
            self._open_message("LED power", [
                "LED control is not verified over the USB cable.",
                "",
                "Use the 2.4 GHz receiver or Bluetooth for lighting.",
            ])
            return
        if not self.lighting:
            self._open_message("LED power", [
                "Lighting state is unknown.",
                "",
                "Refresh the status first with r.",
            ])
            return
        power = "off" if self.lighting.get("power") == "on" else "on"
        self._run_action("light-power", lambda: self.backend.set_light_power(power))

    def _run_action(self, label: str, action) -> bool:
        if self.busy:
            self._log("warn", f"Busy: {self.busy_label}; wait for it to finish")
            return False
        self.modal = None
        return self._submit(label, action)

    # ------------------------------------------------------------------ drawing

    def _safe_addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        if self.stdscr is None:
            return
        rows, cols = self.stdscr.getmaxyx()
        if y < 0 or y >= rows or x >= cols:
            return
        text = str(text)
        if x < 0:
            text = text[-x:]
            x = 0
        text = text[:max(0, cols - x)]
        try:
            self.stdscr.addstr(y, x, text, attr)
        except curses.error:
            pass

    def _draw_box(self, y: int, x: int, height: int, width: int, title: str = "") -> None:
        if height < 2 or width < 4:
            return
        box = self.box
        self._safe_addstr(y, x, box["tl"] + box["h"] * (width - 2) + box["tr"], self.attr_border)
        if title:
            self._safe_addstr(y, x + 2, f" {title} ", self.attr_title)
        for row in range(1, height - 1):
            self._safe_addstr(y + row, x, box["v"], self.attr_border)
            self._safe_addstr(y + row, x + width - 1, box["v"], self.attr_border)
        self._safe_addstr(y + height - 1, x, box["bl"] + box["h"] * (width - 2) + box["br"], self.attr_border)

    def _draw(self) -> None:
        if self.stdscr is None:
            return
        self.stdscr.erase()
        rows, cols = self.stdscr.getmaxyx()
        if rows < MIN_HEIGHT or cols < MIN_WIDTH:
            self._draw_small(rows, cols)
            self.stdscr.refresh()
            return

        header_left = " X11SE Mouse Control"
        header_right = self._summary() + " "
        header = header_left + " " * max(1, cols - len(header_left) - len(header_right)) + header_right
        self._safe_addstr(0, 0, header, self.attr_header)
        self._safe_addstr(1, 0, self.box["h"] * cols, self.attr_border)

        status_lines = format_status_lines(
            self.status, self.lighting, self.presets,
            active_device_path(self.devices, (self.status or {}).get("transport")),
            width=cols - 4,
        )
        menu_rows = self._menu_rows(cols)
        footer_height = len(menu_rows) + 2
        max_status = max(4, rows - footer_height - 5)
        if len(status_lines) > max_status - 2:
            status_lines = status_lines[:max_status - 3] + ["..."]
        status_height = len(status_lines) + 2
        self._draw_box(2, 0, status_height, cols, "Status")
        connected = bool((self.status or {}).get("connected"))
        for index, line in enumerate(status_lines):
            attr = self.attr_normal
            if index == 0:
                attr = self.attr_warn if self.status is None else (self.attr_ok if connected else self.attr_error)
            elif line.lstrip().startswith(("Error", "Hint")):
                attr = self.attr_error if line.lstrip().startswith("Error") else self.attr_warn
            self._safe_addstr(3 + index, 2, line, attr)

        activity_top = 2 + status_height + 1
        activity_height = rows - footer_height - activity_top
        if activity_height >= 3:
            self._draw_box(activity_top, 0, activity_height, cols, "Activity")
            visible = self.logs[-max(0, activity_height - 2):]
            for index, (stamp, level, message) in enumerate(visible):
                text = f"{stamp}  {message}"[:cols - 4]
                self._safe_addstr(activity_top + 1 + index, 2, text, self._level_attr(level))

        footer_top = rows - footer_height
        for row_index, row in enumerate(menu_rows):
            x = 0
            for text, selected in row:
                attr = self.attr_selected if selected else self.attr_dim
                self._safe_addstr(footer_top + row_index, x, text, attr)
                x += len(text)
        self._safe_addstr(rows - 2, 0, " Arrows/Tab move - Enter selects", self.attr_dim)
        self._safe_addstr(rows - 1, 0, self._footer_status(), self.attr_dim)

        if self.modal is not None:
            self._draw_modal(rows, cols)
        self.stdscr.refresh()

    def _draw_small(self, rows: int, cols: int) -> None:
        message = f"Terminal too small: need at least {MIN_WIDTH}x{MIN_HEIGHT} (current {cols}x{rows})."
        self._safe_addstr(max(0, rows // 2 - 1), 0, message[:cols], self.attr_error)
        self._safe_addstr(max(0, rows // 2), 0, "Press q to quit."[:cols], self.attr_dim)

    def _summary(self) -> str:
        now = time.strftime("%H:%M:%S")
        if not self.status:
            return f"starting - {now}"
        if not self.status.get("connected"):
            return f"no device - {now}"
        transport = self.status.get("transport") or "receiver"
        device = active_device_path(self.devices, transport) or "--"
        return f"{TRANSPORT_LABELS.get(transport, transport)} - {device} - {now}"

    def _footer_status(self) -> str:
        if self.quit_requested:
            return " Waiting for the current operation to finish before quitting..." if self.busy else " Closing..."
        if self.busy:
            spinner = "|/-\\"[int(time.monotonic() * 4) % 4]
            return f" {spinner} {self.busy_label}..."
        if self.status is None:
            return " Starting dashboard..."
        updated = self.status_time or "--:--:--"
        if not self.status.get("connected"):
            return f" Not connected - select Refresh - updated {updated}"
        hint = MENU_ITEMS[self.focus][2]
        return f" Updated {updated} - {hint}"

    def _menu_rows(self, width: int) -> list[list[tuple[str, bool]]]:
        """Lay the action bar out into rows, marking the focused item."""
        rows: list[list[tuple[str, bool]]] = []
        row: list[tuple[str, bool]] = []
        used = 0
        for index, (shortcut, label, _) in enumerate(MENU_ITEMS):
            text = f" {shortcut} {label} "
            if row and used + len(text) > width:
                rows.append(row)
                row = []
                used = 0
            row.append((text, index == self.focus))
            used += len(text)
        if row:
            rows.append(row)
        return rows

    def _level_attr(self, level: str) -> int:
        return {
            "success": self.attr_ok,
            "warn": self.attr_warn,
            "error": self.attr_error,
            "info": self.attr_dim,
        }.get(level, self.attr_normal)

    def _draw_modal(self, rows: int, cols: int) -> None:
        modal = self.modal
        if modal is None:
            return
        kind = modal["kind"]
        title = modal["title"]
        error = modal.get("error") or ""

        if kind == "message":
            raw = modal["lines"]
            width = min(max([len(line) for line in raw] + [40]) + 4, cols - 4)
            lines = _wrap_lines(raw, width - 4)
            height = min(len(lines) + 2, rows - 2)
            top = max(0, (rows - height) // 2)
            left = max(0, (cols - width) // 2)
            self._draw_box(top, left, height, width, title)
            for index, line in enumerate(lines[:height - 2]):
                attr = self.attr_error if error and error in line else self.attr_normal
                self._safe_addstr(top + 1 + index, left + 2, line, attr)
            return

        if kind == "list":
            modal["offset"] = min(modal["offset"], modal["index"])
            line_count = 4  # info, blank, blank, hint
            max_items = max(1, rows - 4 - line_count)
            if modal["index"] >= modal["offset"] + max_items:
                modal["offset"] = modal["index"] - max_items + 1
            labels = modal["labels"]
            label_width = max([len(label) for label in labels] + [20]) + 22
            width = min(max(60, label_width, len(modal.get("hint", "")) + 4), cols - 4)
            lines = [modal.get("info", ""), ""]
            for index in range(modal["offset"], min(len(labels), modal["offset"] + max_items)):
                marker = ">" if index == modal["index"] else " "
                suffix = "   (current)" if modal["items"][index] == modal.get("current") else ""
                lines.append(f" {marker}  {labels[index]}{suffix}")
            lines += ["", modal.get("hint", "")]
            if error:
                lines.insert(-2, " " + error)
            height = min(len(lines) + 2, rows - 2)
            top = max(0, (rows - height) // 2)
            left = max(0, (cols - width) // 2)
            self._draw_box(top, left, height, width, title)
            for index, line in enumerate(lines[:height - 2]):
                attr = self.attr_error if error and error in line else self.attr_normal
                if line.startswith(" >"):
                    attr = self.attr_ok
                self._safe_addstr(top + 1 + index, left + 2, line[:width - 4], attr)
            return

        if kind == "custom_dpi":
            value = modal.get("text", "")
            lines = [
                " Enter a DPI value from 50 to 22000.",
                "",
                f"   {value}_",
            ]
            if error:
                lines += ["", " " + error]
            lines += ["", " Enter apply - Esc cancel - digits only"]
            width = min(max(56, len(error) + 6), cols - 4)
            height = len(lines) + 2
            top = max(0, (rows - height) // 2)
            left = max(0, (cols - width) // 2)
            self._draw_box(top, left, height, width, title)
            for index, line in enumerate(lines):
                attr = self.attr_error if error and error in line else self.attr_normal
                self._safe_addstr(top + 1 + index, left + 2, line[:width - 4], attr)
            return

        if kind == "color":
            current = self.lighting or {}
            value = modal.get("text", "")
            lines = [
                f" Current: {current.get('color') or '--'}  -  Power: {current.get('power') or 'unknown'}",
                "",
                "  [1] red      [2] green    [3] blue",
                "  [4] white    [5] cyan     [6] magenta",
                "  [7] yellow   [8] orange",
                "",
                f"  Custom: {value}_",
            ]
            if error:
                lines += ["", "  " + error]
            lines += ["", " Enter apply - Esc cancel - 1-8 quick palette"]
            width = min(max(58, len(error) + 8), cols - 4)
            height = len(lines) + 2
            top = max(0, (rows - height) // 2)
            left = max(0, (cols - width) // 2)
            self._draw_box(top, left, height, width, title)
            for index, line in enumerate(lines):
                attr = self.attr_error if error and error in line else self.attr_normal
                self._safe_addstr(top + 1 + index, left + 2, line[:width - 4], attr)


def run(backend: Backend) -> int:
    """Run the interactive dashboard using a CLI-backed operation provider."""
    return App(backend).run()
