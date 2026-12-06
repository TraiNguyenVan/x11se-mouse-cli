import contextlib
import curses
import importlib.machinery
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import x11se_tui as tui
from model_catalog import X11SE

loader = importlib.machinery.SourceFileLoader(
    "x11se_cli_tui", str(Path(__file__).resolve().parents[1] / "bin/x11se-mouse"))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


class TuiEntryTests(unittest.TestCase):
    def test_no_command_launches_tui(self):
        with patch.object(cli, "launch_tui", return_value=0) as launch:
            self.assertEqual(cli.main([]), 0)
        launch.assert_called_once_with(None, False)

    def test_tui_subcommand_launches_tui(self):
        with patch.object(cli, "launch_tui", return_value=0) as launch:
            self.assertEqual(cli.main(["tui"]), 0)
        launch.assert_called_once_with(None, False)

    def test_no_command_keeps_global_device_and_debug(self):
        with patch.object(cli, "launch_tui", return_value=0) as launch:
            self.assertEqual(cli.main(["--device", "/dev/hidraw9", "--debug"]), 0)
        launch.assert_called_once_with("/dev/hidraw9", True)

    def test_non_interactive_launch_prints_help_and_fails(self):
        stderr = io.StringIO()
        with patch.object(cli, "_is_interactive_terminal", return_value=False), \
             contextlib.redirect_stderr(stderr):
            self.assertEqual(cli.launch_tui(None), 2)
        self.assertIn("No command given", stderr.getvalue())
        self.assertIn("usage: x11se-mouse", stderr.getvalue())

    def test_no_command_in_a_pipe_does_not_start_curses(self):
        stderr = io.StringIO()
        with patch.object(cli, "_is_interactive_terminal", return_value=False), \
             patch.object(cli.x11se_tui, "run") as run, \
             contextlib.redirect_stderr(stderr):
            self.assertEqual(cli.main([]), 2)
        run.assert_not_called()

    def test_run_cli_json_returns_parsed_payload(self):
        def fake_main(argv):
            print('{"ok":true,"dpi":800}')
            return 0

        with patch.object(cli, "main", side_effect=fake_main):
            self.assertEqual(cli.run_cli_json(["set-dpi", "800"]),
                             (0, {"ok": True, "dpi": 800}))

    def test_run_cli_json_reports_unparseable_output(self):
        def fake_main(argv):
            print("not json")
            return 2

        with patch.object(cli, "main", side_effect=fake_main):
            code, payload = cli.run_cli_json(["broken"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["errorCode"], "invalid_cli_output")


class TuiBackendTests(unittest.TestCase):
    def test_backend_prefixes_explicit_device_and_routes_actions(self):
        calls = []

        def runner(argv):
            calls.append(list(argv))
            return 0, {"ok": True, "dpi": 800, "polling": 500,
                       "color": "#00ff00", "power": "on",
                       "presets": [400, 800], "devices": {"devices": []}}

        backend = cli.TuiBackend(device="/dev/hidraw9", runner=runner)
        self.assertTrue(backend.status()["ok"])
        backend.set_dpi(800)
        backend.set_polling(500)
        backend.set_light_color("#00ff00")
        backend.set_light_power("on")
        self.assertEqual(calls, [
            ["--device", "/dev/hidraw9", "status", "--json"],
            ["--device", "/dev/hidraw9", "set-dpi", "800"],
            ["--device", "/dev/hidraw9", "set-polling", "500"],
            ["--device", "/dev/hidraw9", "set-light-color", "#00ff00"],
            ["--device", "/dev/hidraw9", "set-light-power", "on"],
        ])

    def test_backend_without_device_uses_discovery(self):
        calls = []

        def runner(argv):
            calls.append(list(argv))
            return 0, {"ok": True, "presets": None}

        backend = cli.TuiBackend(runner=runner)
        self.assertIsNone(backend.presets())
        self.assertEqual(calls, [["get-presets"]])

    def test_backend_raises_structured_action_error(self):
        def runner(argv):
            return 2, {"ok": False, "error": "write failed", "errorCode": "write_unverified"}

        with self.assertRaises(tui.ActionError) as caught:
            cli.TuiBackend(runner=runner).set_dpi(1600)
        self.assertEqual(caught.exception.payload["errorCode"], "write_unverified")

    def test_backend_status_error_payload_is_returned(self):
        def runner(argv):
            return 1, {"connected": False, "error": "not found", "errorCode": "mouse_not_found"}

        status = cli.TuiBackend(runner=runner).status()
        self.assertFalse(status["connected"])
        self.assertEqual(status["errorCode"], "mouse_not_found")


class TuiAppStateTests(unittest.TestCase):
    def make_app(self):
        return tui.App(backend=Mock(spec=tui.Backend))

    def test_navigation_wraps_with_tab_and_arrows(self):
        app = self.make_app()
        self.assertEqual(app.focus, 0)
        app._handle_key(9)
        self.assertEqual(app.focus, 1)
        app._handle_key(curses.KEY_RIGHT)
        self.assertEqual(app.focus, 2)
        app._handle_key(curses.KEY_LEFT)
        self.assertEqual(app.focus, 1)
        app._handle_key(curses.KEY_BTAB)
        self.assertEqual(app.focus, 0)
        app._handle_key(curses.KEY_UP)
        self.assertEqual(app.focus, len(tui.MENU_ITEMS) - 1)
        app._handle_key(curses.KEY_DOWN)
        self.assertEqual(app.focus, 0)

    def test_enter_opens_the_focused_action(self):
        app = self.make_app()
        app._handle_key(curses.KEY_LEFT)  # Quit
        app._handle_key(curses.KEY_LEFT)  # Help
        with patch.object(app, "_open_message") as open_message:
            app._handle_key(10)
        open_message.assert_called_once_with("Help", tui.HELP_LINES)

    def test_letter_shortcut_moves_focus_and_opens_action(self):
        app = self.make_app()
        with patch.object(app, "_open_polling") as open_polling:
            app._handle_key(ord("p"))
        open_polling.assert_called_once()
        self.assertEqual(tui.MENU_ITEMS[app.focus][0], "p")

    def test_modal_list_accepts_tab_and_horizontal_arrows(self):
        app = self.make_app()
        app.presets = [400, 800, 1600]
        app.status = {"dpi": 800}
        app._open_presets()
        app._handle_modal_key(curses.KEY_RIGHT)
        assert app.modal is not None
        self.assertEqual(app.modal["index"], 2)
        app._handle_modal_key(curses.KEY_LEFT)
        self.assertEqual(app.modal["index"], 1)
        app._handle_modal_key(9)
        self.assertEqual(app.modal["index"], 2)

    def test_menu_rows_mark_exactly_one_selected_item(self):
        app = self.make_app()
        app.focus = 4
        rows = app._menu_rows(60)
        selected = [text for row in rows for text, on in row if on]
        self.assertEqual(len(selected), 1)
        self.assertIn("Presets", selected[0])
        self.assertTrue(all(len(row) for row in rows))

    def test_footer_shows_snapshot_time_and_no_countdown(self):
        app = self.make_app()
        app.status = {"connected": True}
        app.status_time = "10:11:12"
        text = app._footer_status()
        self.assertIn("Updated 10:11:12", text)
        self.assertNotIn("next refresh", text)

    def test_idle_dashboard_does_not_schedule_device_refreshes(self):
        app = self.make_app()
        screen = Mock()
        screen.getch.side_effect = [-1, -1, ord("q")]
        with patch.object(app, "_submit") as submit, \
             patch.object(app, "_init_colors"), patch.object(app, "_draw"), \
             patch.object(curses, "curs_set"):
            self.assertEqual(app._run(screen), 0)
        submit.assert_called_once_with("bootstrap", app._bootstrap_job)

    def test_dpi_modal_opens_on_the_current_value(self):
        app = self.make_app()
        app.capabilities = X11SE
        app.status = {"connected": True, "dpi": 1600, "stage": 2}
        app._open_dpi()
        modal = app.modal
        assert modal is not None
        self.assertEqual(modal["kind"], "list")
        self.assertEqual(modal["items"][modal["index"]], 1600)
        self.assertIn("stage 2", modal["info"])

    def test_bluetooth_polling_modal_is_read_only(self):
        app = self.make_app()
        app.status = {"connected": True, "transport": "bluetooth"}
        app._open_polling()
        assert app.modal is not None
        self.assertEqual(app.modal["kind"], "message")
        self.assertIn("fixed", app.modal["lines"][0])

    def test_wired_lighting_modal_explains_unsupported_transport(self):
        app = self.make_app()
        app.status = {"connected": True, "transport": "wired"}
        app._open_color()
        assert app.modal is not None
        self.assertEqual(app.modal["kind"], "message")
        self.assertIn("not verified", app.modal["lines"][0])

    def test_color_quick_palette_routes_through_verified_action(self):
        app = self.make_app()
        app.lighting = {"color": "#ff0000", "power": "on"}
        app._open_color()
        with patch.object(app, "_run_action") as run:
            app._handle_modal_key(ord("2"))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], "light-color")

    def test_invalid_custom_dpi_stays_open_with_an_explanation(self):
        app = self.make_app()
        app._open_custom_dpi()
        assert app.modal is not None
        app.modal["text"] = "805"
        with patch.object(app, "_run_action") as run:
            app._handle_modal_key(10)
        run.assert_not_called()
        assert app.modal is not None
        self.assertIn("nearest supported is 800", app.modal["error"])

    def test_quit_during_a_write_is_deferred_and_logged(self):
        app = self.make_app()
        app.busy = True
        app.busy_label = "dpi"
        app._request_quit()
        self.assertTrue(app.quit_requested)
        self.assertIn("Waiting for the current verified operation",
                      "\n".join(message for _, _, message in app.logs))


class TuiHelperTests(unittest.TestCase):
    def test_battery_bar(self):
        self.assertEqual(tui.battery_bar(None), "[----------]")
        self.assertEqual(tui.battery_bar(0), "[----------]")
        self.assertEqual(tui.battery_bar(76), "[########--]")
        self.assertEqual(tui.battery_bar(100), "[##########]")

    def test_custom_dpi_requires_an_exactly_representable_value(self):
        self.assertEqual(tui.parse_custom_dpi("800"), (800, None))
        value, error = tui.parse_custom_dpi("805")
        self.assertIsNone(value)
        assert error is not None
        self.assertIn("nearest supported is 800", error)
        value, error = tui.parse_custom_dpi("12000")
        self.assertIsNone(value)
        self.assertIsNotNone(error)
        value, error = tui.parse_custom_dpi("nope")
        self.assertIsNone(value)
        assert error is not None
        self.assertIn("whole number", error)

    def test_color_normalization(self):
        self.assertEqual(tui.normalize_color("#FF0000"), ("#ff0000", None))
        self.assertEqual(tui.normalize_color("00ff00"), ("#00ff00", None))
        value, error = tui.normalize_color("#00ff0")
        self.assertIsNone(value)
        assert error is not None
        self.assertIn("#RRGGBB", error)

    def test_dpi_candidates_merge_capabilities_and_live_stages(self):
        values = tui.dpi_candidates(X11SE, {"stages": [100, 200, None, 800]})
        self.assertIn(100, values)
        self.assertIn(800, values)
        self.assertIn(400, values)  # default preset
        self.assertIn(50, values)   # verified value
        self.assertEqual(values, sorted(set(values)))

    def test_status_lines_for_connected_receiver(self):
        status = {"connected": True, "transport": "receiver", "battery": 76,
                  "chargeState": "discharging", "dpi": 1600, "stage": 2,
                  "stages": [400, 1600, 2400, None, None, None, None, None],
                  "polling": 1000}
        lines = tui.format_status_lines(status, {"color": "#00ff00", "power": "on"},
                                        [400, 800, 1600], "/dev/hidraw4")
        text = "\n".join(lines)
        self.assertIn("Connection", text)
        self.assertIn("Connected", text)
        self.assertIn("76% (discharging)", text)
        self.assertIn("[1600]", text)
        self.assertIn("stage 2 of 8", text)
        self.assertIn("1000 Hz", text)
        self.assertIn("#00ff00", text)
        self.assertIn("/dev/hidraw4", text)
        self.assertIn("400  800  1600", text)

    def test_status_lines_for_wired_and_bluetooth(self):
        wired = {"connected": True, "transport": "wired", "battery": None, "dpi": 800,
                 "stage": 1, "stages": [800], "polling": 500}
        text = "\n".join(tui.format_status_lines(wired, {"color": "#fff", "power": "on"}))
        self.assertIn("USB cable", text)
        self.assertIn("unsupported over USB", text)

        bluetooth = {"connected": True, "transport": "bluetooth", "battery": 60,
                     "chargeState": "normal", "dpi": 800, "stage": 1,
                     "stages": [800], "polling": None}
        text = "\n".join(tui.format_status_lines(bluetooth, {"color": "#ff00ff", "power": "on"}))
        self.assertIn("fixed ~125 Hz", text)

    def test_status_lines_for_disconnected_device_include_hint(self):
        lines = tui.format_status_lines({"connected": False, "error": "not found",
                                         "errorCode": "mouse_not_found"})
        text = "\n".join(lines)
        self.assertIn("Not found", text)
        self.assertIn("mouse_not_found", text)
        self.assertIn("udev rule", text)

    def test_status_lines_show_detecting_before_bootstrap(self):
        text = "\n".join(tui.format_status_lines(None))
        self.assertIn("Detecting...", text)
        self.assertIn("receiver, USB cable, or Bluetooth", text)

    def test_active_device_path_matches_transport(self):
        devices = {"devices": [
            {"transport": "receiver", "device": "/dev/hidraw4"},
            {"transport": "bluetooth", "device": "/dev/hidraw7"},
        ]}
        self.assertEqual(tui.active_device_path(devices, "receiver"), "/dev/hidraw4")
        self.assertEqual(tui.active_device_path(devices, "bluetooth"), "/dev/hidraw7")
        self.assertIsNone(tui.active_device_path(devices, "wired"))


if __name__ == "__main__":
    unittest.main()
