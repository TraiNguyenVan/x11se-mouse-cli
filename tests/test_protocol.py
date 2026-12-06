import contextlib
import errno
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hid_discovery
import x11se_mouse as mouse
from model_catalog import X11SE, X11SE_BLUETOOTH, X11SE_WIRED

loader = importlib.machinery.SourceFileLoader("x11se_cli", str(Path(__file__).resolve().parents[1] / "bin/x11se-mouse"))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        # The storage checks require trusted parent directories, including the test root.
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        xdg_paths = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "state"),
        })
        xdg_paths.start()
        self.addCleanup(xdg_paths.stop)
        cache_warnings = patch.object(mouse, "CACHE_WARNINGS", [])
        cache_warnings.start()
        self.addCleanup(cache_warnings.stop)

    def test_lighting_color_write_preserves_shared_settings_and_verifies(self):
        original = bytearray.fromhex("050f010004a8ff00ff010402af0000")
        changed = bytearray.fromhex("050f010004a800ff00010401b00000")
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_lighting", side_effect=[original, changed]), \
             patch.object(mouse, "send_feature") as send, patch.object(mouse.time, "sleep"):
            result = mouse.set_lighting_color(42, "#00ff00")
        send.assert_called_once_with(42, changed)
        self.assertEqual(result, {"color": "#00ff00", "verified": True})

    def test_lighting_rejects_bad_checksum(self):
        report = bytearray.fromhex("050f010004a8ff00ff010402ae0000")
        with patch.object(mouse, "read_receiver_feature", return_value=report), \
             self.assertRaises(mouse.MouseError) as caught:
            mouse.read_lighting(42)
        self.assertEqual(caught.exception.code, "invalid_lighting_report")

    def test_lighting_power_preserves_color_and_shared_settings(self):
        original = bytearray.fromhex("050f010004a8ff00ff010402af0000")
        changed = bytearray.fromhex("050f011004a8ff00ff010402bf0000")
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_lighting", side_effect=[original, changed]), \
             patch.object(mouse, "send_feature") as send, patch.object(mouse.time, "sleep"):
            result = mouse.set_lighting_power(42, "on")
        send.assert_called_once_with(42, changed)
        self.assertEqual(result, {"power": "on", "verified": True})

    def test_lighting_off_clears_unverified_effect_and_on_does_not(self):
        report = bytearray.fromhex("050f012004a8ff00ff010402cf0000")
        cleared = bytearray.fromhex("050f010004a8ff00ff010402af0000")
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_lighting", side_effect=[bytearray(report), cleared]), \
             patch.object(mouse, "send_feature") as send, patch.object(mouse.time, "sleep"):
            result = mouse.set_lighting_power(42, "off")
        send.assert_called_once_with(42, cleared)
        self.assertEqual(result, {"power": "off", "verified": True})
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_lighting", return_value=bytearray(report)), \
             patch.object(mouse, "send_feature") as send, self.assertRaises(mouse.MouseError) as caught:
            mouse.set_lighting_power(42, "on")
        self.assertEqual(caught.exception.code, "lighting_effect_unsupported")
        send.assert_not_called()

    def test_lighting_writes_never_accept_invalid_color(self):
        with patch.object(mouse, "send_feature") as send, self.assertRaises(ValueError):
            mouse.set_lighting_color(42, "#00000z")
        send.assert_not_called()

    def test_lighting_refuses_unverified_wired_transport(self):
        output = io.StringIO()
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw8"), \
             patch.object(mouse, "is_bluetooth", return_value=False), \
             patch.object(mouse, "open_device", return_value=(42, "/dev/hidraw8")), \
             patch.object(mouse, "is_wired", return_value=True), patch.object(cli.os, "close"), \
             patch.object(mouse, "set_lighting_color") as change, contextlib.redirect_stdout(output):
            self.assertNotEqual(cli.main(["set-light-color", "#00ff00"]), 0)
        change.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["errorCode"], "lighting_unsupported_transport")

    def test_cache_save_does_not_follow_preplaced_temp_symlink(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            target = root / "victim"
            target.write_text("unchanged")
            cache = root / "x11se-mouse.json"
            cache.with_suffix(".tmp").symlink_to(target)
            with patch.object(cli, "cache_path", return_value=cache):
                cli.save_cached_status({"battery": 55})
            self.assertEqual(target.read_text(), "unchanged")
            self.assertEqual(cache.read_text(), '{"battery":55}')

    def test_private_cache_round_trip_and_permissions(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            cache = Path(directory) / "x11se-mouse" / "status.json"
            with patch.object(cli, "cache_path", return_value=cache):
                cli.save_cached_status({"battery": 55})
                self.assertEqual(cli.load_cached_status(), {"battery": 55})
                self.assertEqual(cache.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
                self.assertEqual(cli.take_cache_warnings(), [])

    def test_unsafe_directory_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            unsafe = root / "unsafe"
            unsafe.mkdir(mode=0o777)
            unsafe.chmod(0o777)
            target = root / "target"
            target.mkdir()
            link = root / "link"
            link.symlink_to(target, target_is_directory=True)
            for base in (unsafe, link):
                with self.subTest(base=base), patch.object(cli, "cache_path", return_value=base / "private" / "status.json"):
                    cli.save_cached_status({"battery": 55})
                    self.assertEqual(cli.take_cache_warnings()[0]["code"], "cache_unavailable")
            self.assertEqual(list(target.iterdir()), [])

    def test_foreign_owned_directory_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            actual_fstat = os.fstat
            def fstat(fd):
                info = actual_fstat(fd)
                if info.st_ino == root.stat().st_ino:
                    return SimpleNamespace(st_uid=os.geteuid() + 1234, st_mode=info.st_mode)
                return info
            with patch.object(cli, "cache_path", return_value=root / "private" / "status.json"), \
                 patch.object(cli.os, "fstat", side_effect=fstat):
                cli.save_cached_status({"battery": 55})
                self.assertEqual(cli.take_cache_warnings()[0]["code"], "cache_unavailable")
            self.assertFalse((root / "private").exists())

    def test_cache_file_symlink_is_not_read_or_written(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            target = root / "victim"
            target.write_text('{"battery":99}')
            cache = root / "status.json"
            cache.symlink_to(target)
            with patch.object(cli, "cache_path", return_value=cache):
                self.assertIsNone(cli.load_cached_status()["battery"])
                cli.save_cached_status({"battery": 55})
                self.assertEqual(len(cli.take_cache_warnings()), 2)
            self.assertEqual(target.read_text(), '{"battery":99}')
            self.assertTrue(cache.is_symlink())

    def test_replacing_cache_entry_during_save_does_not_follow_symlink(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            target = root / "victim"
            target.write_text("unchanged")
            cache = root / "status.json"
            cache.write_text('{}')
            cache.chmod(0o600)
            replace = os.replace
            def swap_before_replace(src, dst, **kwargs):
                cache.unlink()
                cache.symlink_to(target)
                return replace(src, dst, **kwargs)
            with patch.object(cli, "cache_path", return_value=cache), \
                 patch.object(cli.os, "replace", side_effect=swap_before_replace):
                cli.save_cached_status({"battery": 55})
            self.assertEqual(target.read_text(), "unchanged")
            self.assertFalse(cache.is_symlink())
            self.assertEqual(json.loads(cache.read_text()), {"battery": 55})

    def test_swapped_directory_does_not_redirect_write(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            private = root / "private"
            private.mkdir(mode=0o700)
            external = root / "external"
            external.mkdir()
            cache = private / "status.json"
            replace = os.replace
            def swap_before_replace(src, dst, **kwargs):
                private.rename(root / "moved")
                private.symlink_to(external, target_is_directory=True)
                return replace(src, dst, **kwargs)
            with patch.object(cli, "cache_path", return_value=cache), \
                 patch.object(cli.os, "replace", side_effect=swap_before_replace):
                cli.save_cached_status({"battery": 55})
            self.assertEqual(list(external.iterdir()), [])
            self.assertEqual(json.loads((root / "moved" / "status.json").read_text()), {"battery": 55})

    def test_status_continues_when_cache_is_unsafe(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            root.chmod(0o777)
            device_fd = os.open(os.devnull, os.O_RDONLY)
            with patch.object(cli, "cache_path", return_value=root / "private" / "status.json"), \
                 patch.object(mouse, "find_hidraw", return_value="/dev/hidraw2"), \
                 patch.object(mouse, "is_bluetooth", return_value=False), \
                 patch.object(mouse, "open_device", return_value=(device_fd, "mock")), \
                 patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
                 patch.object(mouse, "drain_events"), \
                 patch.object(mouse, "query_status", return_value={"connected": True, "dpi": 800}):
                result = cli.status_once(None)
            self.assertTrue(result["connected"])
            self.assertEqual(result["dpi"], 800)
            self.assertTrue(any(w["code"] == "cache_unavailable" for w in result["warnings"]))

    def test_receiver_refresh_does_not_return_cached_battery(self):
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw2"), \
             patch.object(mouse, "is_bluetooth", return_value=False), \
             patch.object(mouse, "is_wired", return_value=False), \
             patch.object(mouse, "open_device", return_value=(os.open(os.devnull, os.O_RDONLY), "mock")), \
             patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "drain_events", return_value=False) as drain, \
             patch.object(mouse, "query_status", return_value={"connected": True, "battery": None}), \
             patch.object(cli, "load_cached_status", return_value={"battery": 86, "chargeState": "normal"}), \
             patch.object(cli, "save_cached_status"):
            result = cli.status_once(None)
        self.assertIsNone(result["battery"])
        self.assertNotIn("chargeState", result)
        self.assertGreater(drain.call_args.kwargs["timeout"], 0)

    def test_presets_existing_file_round_trip(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            path = Path(directory) / "x11se-mouse" / "presets.json"
            path.parent.mkdir(mode=0o700)
            values = X11SE["defaultPresets"]
            path.write_text(json.dumps(values))
            path.chmod(0o600)
            with patch.object(cli, "presets_path", return_value=path):
                self.assertEqual(cli.load_presets(), values)
                changed = [450] + values[1:]
                cli.save_presets(changed)
                self.assertEqual(cli.load_presets(), changed)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_unsafe_default_directories_use_private_mouse_storage(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            home = Path(directory)
            for name in (".config", ".local"):
                folder = home / name
                folder.mkdir()
                folder.chmod(0o775)
            with patch.object(cli.Path, "home", return_value=home), patch.dict(os.environ, {
                "XDG_CONFIG_HOME": "", "XDG_STATE_HOME": "",
            }):
                cli.save_presets(X11SE["defaultPresets"])
                cli.save_cached_status({"battery": 55})
                self.assertEqual(cli.load_presets(), X11SE["defaultPresets"])
                self.assertEqual(cli.load_cached_status(), {"battery": 55})
                self.assertEqual(cli.take_cache_warnings(), [])
            private = home / ".x11se-mouse"
            self.assertEqual(private.stat().st_mode & 0o777, 0o700)
            for name in ("presets.json", "status.json"):
                self.assertEqual((private / name).stat().st_mode & 0o777, 0o600)
            self.assertEqual(list((home / ".config").iterdir()), [])
            self.assertEqual(list((home / ".local").iterdir()), [])

    def test_default_directory_open_permission_denied_uses_fallback(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            home = Path(directory)
            for name in (".config", ".local"):
                (home / name).mkdir(mode=0o700)

            open_file = os.open

            def open_directory(path, *args, **kwargs):
                if path in (".config", ".local"):
                    raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
                return open_file(path, *args, **kwargs)

            with patch.object(cli.Path, "home", return_value=home), patch.dict(os.environ, {
                "XDG_CONFIG_HOME": "", "XDG_STATE_HOME": "",
            }), patch.object(cli.os, "open", side_effect=open_directory):
                cli.save_presets(X11SE["defaultPresets"])
                cli.save_cached_status({"battery": 55})
                self.assertEqual(cli.load_presets(), X11SE["defaultPresets"])
                self.assertEqual(cli.load_cached_status(), {"battery": 55})
                self.assertEqual(cli.take_cache_warnings(), [])

    def test_unsafe_explicit_directory_does_not_use_fallback(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            home = Path(directory)
            unsafe = home / "unsafe"
            unsafe.mkdir()
            unsafe.chmod(0o775)
            with patch.object(cli.Path, "home", return_value=home), patch.dict(os.environ, {
                "XDG_CONFIG_HOME": str(unsafe), "XDG_STATE_HOME": str(unsafe),
            }):
                with self.assertRaises(PermissionError):
                    cli.save_presets(X11SE["defaultPresets"])
                cli.save_cached_status({"battery": 55})
                self.assertEqual(cli.take_cache_warnings()[0]["code"], "cache_unavailable")
            self.assertFalse((home / ".x11se-mouse").exists())

    def test_presets_reject_symlinks_and_unsafe_directory(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            target = root / "victim"
            target.write_text("unchanged")
            path = root / "x11se-presets.json"
            path.symlink_to(target)
            with patch.object(cli, "presets_path", return_value=path):
                with self.assertRaises(OSError): cli.load_presets()
                with self.assertRaises(OSError): cli.save_presets(X11SE["defaultPresets"])
            self.assertEqual(target.read_text(), "unchanged")
            unsafe = root / "unsafe"
            unsafe.mkdir(mode=0o777)
            unsafe.chmod(0o777)
            with patch.object(cli, "presets_path", return_value=unsafe / path.name), \
                 self.assertRaises(PermissionError):
                cli.save_presets(X11SE["defaultPresets"])
            self.assertFalse((unsafe / path.name).exists())
            link = root / "link"
            link.symlink_to(unsafe, target_is_directory=True)
            with patch.object(cli, "presets_path", return_value=link / path.name), self.assertRaises(OSError):
                cli.save_presets(X11SE["defaultPresets"])

    def test_presets_entry_swap_does_not_write_target(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            path = root / "x11se-presets.json"
            target = root / "victim"
            path.write_text("[]")
            path.chmod(0o600)
            target.write_text("unchanged")
            replace = os.replace
            def swap(src, dst, **kwargs):
                path.unlink()
                path.symlink_to(target)
                return replace(src, dst, **kwargs)
            with patch.object(cli, "presets_path", return_value=path), patch.object(cli.os, "replace", side_effect=swap):
                cli.save_presets(X11SE["defaultPresets"])
            self.assertEqual(target.read_text(), "unchanged")
            self.assertEqual(json.loads(path.read_text()), X11SE["defaultPresets"])

    def test_presets_cli_reports_unsafe_path_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            root.chmod(0o777)
            with patch.object(cli, "presets_path", return_value=root / "presets.json"):
                for args in (["get-presets"], ["save-presets", json.dumps(X11SE["defaultPresets"])]):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(cli.main(args), 2)
                    self.assertFalse(json.loads(output.getvalue())["ok"])
            with self.assertRaises(ValueError): cli.save_presets([800] * 7)

    def report(self):
        packet = bytearray(56)
        packet[0:3] = bytes([mouse.DPI_REPORT, 56, 1])
        packet[5] = 1
        packet[8] = 0x12
        packet[24] = 1
        packet[25] = 0xff
        packet[49] = 3
        packet[50:52] = sum(packet[3:50]).to_bytes(2, "big")
        return packet

    def test_dpi_encode_decode_and_active_stage_update(self):
        self.assertEqual(mouse.encode_dpi(800), (0x12, 0, False, False))
        self.assertEqual(mouse.encode_dpi(22000)[2:], (True, False))
        packet = self.report()
        original = mouse.decode_dpi_report(packet)
        assert original is not None
        self.assertEqual(original["dpi"], 800)
        changed = mouse.update_dpi_report(packet, 1600)
        info = mouse.decode_dpi_report(changed)
        assert info is not None
        self.assertEqual(info["dpi"], 1600)
        self.assertEqual(info["stage"], 1)
        self.assertEqual(changed[25:50], packet[25:50])

    def test_polling_report_encodes_supported_rates(self):
        self.assertEqual(mouse.decode_polling_report(mouse.encode_polling_report(500)), 500)
        self.assertEqual(mouse.encode_polling_report(1000)[3:5], bytes([1, 0xFE]))
        with self.assertRaises(ValueError):
            mouse.encode_polling_report(333)

    def test_polling_write_accepts_matching_readback_when_ack_is_lost(self):
        with patch.object(mouse, "drain_events"), \
             patch.object(mouse, "send_feature"), \
             patch.object(mouse, "wait_for_command_confirmation",
                          side_effect=mouse.MouseError("Receiver did not acknowledge report 0x06")), \
             patch.object(mouse, "read_feature", return_value=mouse.encode_polling_report(500)), \
             patch.object(mouse.time, "sleep"):
            self.assertEqual(mouse.set_polling(1, 500), (500, False))

    def test_polling_write_rejects_mismatched_readback(self):
        with patch.object(mouse, "drain_events"), \
             patch.object(mouse, "send_feature"), \
             patch.object(mouse, "wait_for_command_confirmation"), \
             patch.object(mouse, "read_feature", return_value=mouse.encode_polling_report(250)), \
             patch.object(mouse.time, "sleep"), self.assertRaisesRegex(mouse.MouseError, "reported 250 Hz"):
            mouse.set_polling(1, 500)

    def test_common_dpi_presets_round_trip_exactly(self):
        for dpi in mouse.COMMON_DPI_PRESETS:
            with self.subTest(dpi=dpi):
                encoded = mouse.encode_dpi(dpi)
                self.assertEqual(mouse.decode_dpi_value(*encoded), dpi)
        self.assertEqual(mouse.COMMON_DPI_PRESETS, (400, 800, 1600, 2400, 3200, 5000, 22000))

    def test_capabilities_cli_matches_protocol(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(mouse, "open_device", side_effect=AssertionError("unexpected HID access")):
            self.assertEqual(cli.main(["capabilities"]), 0)
        model = json.loads(output.getvalue())
        self.assertEqual(model, X11SE)
        self.assertEqual(tuple(model["defaultPresets"]), mouse.COMMON_DPI_PRESETS)
        self.assertEqual(model["pollingRates"], sorted(mouse.POLLING_CODES))

    def test_discovery_matches_only_registered_identity_and_interface(self):
        path = "/sys/class/hidraw/hidraw9"
        def discover(identity, interface):
            def open_file(name, *args, **kwargs):
                content = f"HID_ID={identity}\n" if name.endswith("uevent") else interface
                return mock_open(read_data=content)()
            with patch.object(hid_discovery.glob, "glob", return_value=[path]), \
                 patch.object(hid_discovery.os.path, "realpath", return_value="/sys/usb/1/device"), \
                 patch("builtins.open", side_effect=open_file):
                return hid_discovery.find_hidraw([X11SE], [])
        self.assertEqual(discover("0003:00001D57:0000FA60", "02"), (X11SE, "/dev/hidraw9"))
        self.assertIsNone(discover("0003:00001D57:0000FA61", "02"))
        self.assertIsNone(discover("0003:00001D57:0000FA60", "01"))

    def test_wired_device_is_selected_over_receiver(self):
        def discovery(models, errors):
            return (X11SE_WIRED, "/dev/hidraw8") if models == (X11SE_WIRED,) else None
        with patch.object(hid_discovery, "find_hidraw", side_effect=discovery):
            self.assertEqual(mouse.find_hidraw(), "/dev/hidraw8")

    def test_explicit_hidraw_device_requires_matching_usb_interface(self):
        with patch.object(hid_discovery, "_read_uevent", return_value=("0003:00001D57:00002125", "")), \
             patch.object(hid_discovery, "_usb_interface", return_value="02") as interface, \
             patch.object(mouse.os, "open", return_value=42) as open_node:
            self.assertTrue(mouse.is_wired("/dev/hidraw8"))
            self.assertEqual(mouse.open_device("/dev/hidraw8"), (42, "/dev/hidraw8"))
            open_node.reset_mock()
            interface.return_value = "01"
            with self.assertRaises(mouse.MouseError) as error:
                mouse.open_device("/dev/hidraw8")
            self.assertEqual(error.exception.code, "unsupported_device")
            open_node.assert_not_called()

    def test_bluetooth_write_requires_ack_from_selected_characteristic(self):
        fee3 = "/org/bluez/hci0/dev_78_87_12_EF_F5_05/service0001/char0002"
        fee4 = "/org/bluez/hci0/dev_78_87_12_EF_F5_05/service0001/char0004"
        header = f"[CHG] Attribute {fee4} Value:".encode()
        for ack_lines, verified in (
            ([b"[CHG] Other attribute Value:", b"07 50 00 04"], False),
            ([header, b"07 50 00 05"], False),
            ([header, b"07 50 00 04"], True),
        ):
            with self.subTest(ack=ack_lines), \
                 patch.object(mouse, "bluetooth_gatt_paths", return_value=(fee3, fee4)), \
                 patch.object(mouse.subprocess, "Popen"), \
                 patch.object(mouse, "bluetoothctl_output", side_effect=[iter([b"Notify started"]), iter(ack_lines)]), \
                 patch.object(mouse, "bluetooth_busctl") as busctl:
                if verified:
                    self.assertTrue(mouse.bluetooth_gatt_write_and_verify("78:87:12:ef:f5:05", b"\x04", 4))
                else:
                    with self.assertRaises(mouse.MouseError) as error:
                        mouse.bluetooth_gatt_write_and_verify("78:87:12:ef:f5:05", b"\x04", 4)
                    self.assertEqual(error.exception.code, "bluetooth_write_unverified")
                busctl.assert_called_once_with(
                    "call", "org.bluez", fee3, "org.bluez.GattCharacteristic1", "WriteValue",
                    "aya{sv}", "1", "4", "1", "type", "s", "request", timeout=3.0,
                )

    def test_discovery_falls_back_to_receiver_after_wired_removal(self):
        def discovery(models, errors):
            return (X11SE, "/dev/hidraw2") if models == (X11SE,) else None
        with patch.object(hid_discovery, "find_hidraw", side_effect=discovery):
            self.assertEqual(mouse.find_hidraw(), "/dev/hidraw2")
            self.assertFalse(mouse.is_wired("/dev/hidraw2"))

    def test_devices_reports_both_transports_without_opening_hid(self):
        def discovery(models, errors):
            return (models[0], "/dev/hidraw2" if models[0] is X11SE else "/dev/hidraw8")
        output = io.StringIO()
        with patch.object(hid_discovery, "find_hidraw", side_effect=discovery), \
             patch.object(mouse, "open_device", side_effect=AssertionError("unexpected HID access")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["devices"]), 0)
        self.assertEqual(json.loads(output.getvalue())["devices"], [
            {"transport": "receiver", "device": "/dev/hidraw2", "supported": True},
            {"transport": "wired", "device": "/dev/hidraw8", "supported": True},
            {"transport": "bluetooth", "device": "/dev/hidraw8", "supported": True},
        ])

    def test_wired_version_probe_uses_vendor_read_sequence(self):
        output = io.StringIO()
        report = bytearray.fromhex("0b08000701000000")
        with patch.object(hid_discovery, "find_hidraw", return_value=(X11SE_WIRED, "/dev/hidraw8")), \
             patch.object(cli.os, "open", return_value=42), patch.object(cli.os, "close") as close, \
             patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_wired_feature", return_value=report) as read, contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["probe-wired"]), 0)
        read.assert_called_once_with(42, 0x0b, 8, profile=0)
        close.assert_called_once_with(42)
        self.assertEqual(json.loads(output.getvalue())["report"], report.hex())

    def test_feature_read_uses_requested_profile_in_handshake(self):
        calls = []
        def ioctl(fd, request, buffer, mutate):
            calls.append(bytes(buffer))
            if len(calls) == 2:
                buffer[1] = 1
        with patch.object(mouse.fcntl, "ioctl", side_effect=ioctl), patch.object(mouse.time, "sleep"):
            mouse.read_feature(42, 0x0b, 8, profile=0)
        self.assertEqual(calls[0], bytes.fromhex("a00b080000000000"))
        self.assertEqual(calls[1], bytes.fromhex("a000000000000000"))
        self.assertEqual(calls[2], bytes.fromhex("0b00000000000000"))

    def test_wired_status_decodes_observed_reports(self):
        reports = [bytearray.fromhex(value) for value in (
            "0b08010700000000", "06090102fd00000000",
            "04380100013f20201225384b75810000000000000001000001ff000000ff000000ffffff0000ffffff00ffff4000ffffff020f6700000000")]
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_wired_feature", side_effect=reports):
            status = mouse.wired_status(42)
        self.assertEqual((status["dpi"], status["polling"], status["stage"]), (800, 500, 1))

    def test_wired_read_retries_only_stalled_handshake(self):
        import errno
        stalled = mouse.MouseError("stalled", details={"errno": errno.EPIPE})
        report = bytearray.fromhex("06090102fd00000000")
        with patch.object(mouse, "read_feature", side_effect=[stalled, report]) as read, \
             patch.object(mouse.time, "sleep"):
            self.assertEqual(mouse.read_wired_feature(42, 6, 9), report)
        self.assertEqual(read.call_count, 2)

    def test_wired_read_rejects_another_profile(self):
        other = bytearray.fromhex("06090201fe00000000")
        expected = bytearray.fromhex("06090102fd00000000")
        with patch.object(mouse, "read_feature", side_effect=[other, expected]), \
             patch.object(mouse.time, "sleep"):
            self.assertEqual(mouse.read_wired_feature(42, 6, 9), expected)

    def test_receiver_retries_transient_read_denial(self):
        denied = mouse.MouseError("not ready", code="hid_read_denied")
        report = bytearray.fromhex("06090102fd00000000")
        with patch.object(mouse, "read_feature", side_effect=[denied, report]) as read, \
             patch.object(mouse.time, "sleep"):
            self.assertEqual(mouse.read_receiver_feature(42, 6, 9), report)
        self.assertEqual(read.call_count, 2)

    def test_wired_polling_write_is_verified(self):
        version = bytearray.fromhex("0b08010700000000")
        polling = bytearray.fromhex("06090104fb00000000")
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_wired_feature", side_effect=[version, polling]), \
             patch.object(mouse, "send_feature") as send, patch.object(mouse.time, "sleep"):
            result = mouse.set_wired(42, "set-polling", 250)
        send.assert_called_once_with(42, mouse.encode_polling_report(250))
        self.assertTrue(result["verified"])
        self.assertEqual(result["polling"], 250)

    def test_wired_write_rejects_other_model(self):
        version = bytearray.fromhex("0b08010800000000")
        with patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "read_wired_feature", return_value=version), \
             patch.object(mouse, "send_feature") as send, self.assertRaises(mouse.MouseError):
            mouse.set_wired(42, "set-polling", 250)
        send.assert_not_called()

    def test_status_cli_json_contract(self):
        expected = {"connected": True, "battery": 55, "dpi": 800, "polling": 500, "stage": 1}
        output = io.StringIO()
        with patch.object(cli, "status_once", return_value=expected), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["status", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue()), expected)

    def test_command_ack_matches_report_id_and_status(self):
        self.assertEqual(mouse.parse_command_confirmation(bytes([0, 0, 0x50, 0, 0x04]), 0x04), 0)
        self.assertEqual(mouse.parse_command_confirmation(bytes([0, 0, 0x50, 1, 0x06]), 0x06), 1)
        self.assertIsNone(mouse.parse_command_confirmation(bytes([0, 0, 0x50, 0, 0x06]), 0x04))

    def test_battery_event_validation(self):
        self.assertEqual(mouse.parse_event(bytes([0, 0, 0x40, 3, 59])),
                         {"battery": 59, "chargeState": "charging"})
        self.assertIsNone(mouse.parse_event(bytes([0, 0, 0x40, 3, 101])))

    def test_bluetooth_discovery_matches_bus_and_name_without_usb_interface(self):
        path = "/sys/class/hidraw/hidraw9"
        opened = []
        def open_file(name, *args, **kwargs):
            opened.append(name)
            if not name.endswith("uevent"):
                raise AssertionError("Bluetooth discovery must not read a USB interface")
            return mock_open(read_data=(
                "HID_ID=0005:0000045E:00000007\n"
                "HID_NAME=X11SEmouse2\n"
                "HID_UNIQ=78:87:12:ef:f5:05\n"))()
        with patch.object(hid_discovery.glob, "glob", return_value=[path]), \
             patch("builtins.open", side_effect=open_file):
            self.assertEqual(hid_discovery.find_hidraw([X11SE_BLUETOOTH], []),
                             (X11SE_BLUETOOTH, "/dev/hidraw9"))
        self.assertTrue(opened)
        self.assertTrue(all(name.endswith("uevent") for name in opened))

    def test_bluetooth_discovery_rejects_other_bus_or_name(self):
        def discover(identity, name):
            def open_file(path, *args, **kwargs):
                return mock_open(read_data=f"HID_ID={identity}\nHID_NAME={name}\n")()
            with patch.object(hid_discovery.glob, "glob", return_value=["/sys/class/hidraw/hidraw9"]), \
                 patch("builtins.open", side_effect=open_file):
                return hid_discovery.find_hidraw([X11SE_BLUETOOTH], [])
        self.assertIsNone(discover("0003:0000045E:00000007", "X11SEmouse2"))
        self.assertIsNone(discover("0005:0000045E:00000007", "Other Mouse"))
        self.assertEqual(discover("0005:0000045E:00000007", "x11semouse2"),
                         (X11SE_BLUETOOTH, "/dev/hidraw9"))

    def test_discovery_falls_back_to_bluetooth_when_receiver_is_absent(self):
        def discovery(models, errors):
            return (X11SE_BLUETOOTH, "/dev/hidraw9") if models == (X11SE_BLUETOOTH,) else None
        with patch.object(hid_discovery, "find_hidraw", side_effect=discovery):
            self.assertEqual(mouse.find_hidraw(), "/dev/hidraw9")

    def test_active_bluetooth_link_is_selected_before_passive_receiver(self):
        def discovery(models, errors):
            if models == (X11SE,):
                return (X11SE, "/dev/hidraw5")
            if models == (X11SE_BLUETOOTH,):
                return (X11SE_BLUETOOTH, "/dev/hidraw9")
            return None
        with patch.object(hid_discovery, "find_hidraw", side_effect=discovery):
            self.assertEqual(mouse.find_hidraw(), "/dev/hidraw9")

    def test_bluetooth_identity_requires_bluetooth_bus_and_x11se_name(self):
        identity = {"bus": "0005", "vendor": "0000045E", "product": "00000007",
                    "name": "X11SEmouse2", "uniq": "78:87:12:EF:F5:05"}
        with patch.object(hid_discovery, "hid_identity", return_value=identity):
            self.assertTrue(mouse.is_bluetooth("/dev/hidraw9"))
            self.assertEqual(hid_discovery.bluetooth_address("/dev/hidraw9"), "78:87:12:ef:f5:05")
        with patch.object(hid_discovery, "hid_identity", return_value={**identity, "bus": "0003"}):
            self.assertFalse(mouse.is_bluetooth("/dev/hidraw9"))
            self.assertIsNone(hid_discovery.bluetooth_address("/dev/hidraw9"))
        with patch.object(hid_discovery, "hid_identity", return_value={**identity, "uniq": ""}):
            self.assertIsNone(hid_discovery.bluetooth_address("/dev/hidraw9"))

    def test_bluetooth_battery_parser_accepts_only_valid_bluez_levels(self):
        self.assertEqual(mouse.parse_bluetooth_battery("\tBattery Percentage: 0x53 (83)\n"), 83)
        self.assertIsNone(mouse.parse_bluetooth_battery(""))
        self.assertIsNone(mouse.parse_bluetooth_battery("\tBattery Percentage: 0x65 (101)\n"))
        self.assertIsNone(mouse.parse_bluetooth_battery("\tBattery Percentage: 0x53 (83\n"))

    def test_bluetooth_status_reads_bluez_without_hid_access(self):
        completed = SimpleNamespace(stdout="\tBattery Percentage: 0x53 (83)\n", returncode=0)
        with patch.object(hid_discovery, "bluetooth_address", return_value="78:87:12:ef:f5:05"), \
             patch.object(mouse.subprocess, "run", return_value=completed) as run:
            status = mouse.bluetooth_status("/dev/hidraw9")
        self.assertEqual(status["transport"], "bluetooth")
        self.assertEqual(status["battery"], 83)
        self.assertIsNone(status["dpi"])
        self.assertIsNone(status["polling"])
        self.assertTrue(status["settingsAvailable"])
        self.assertEqual(run.call_args.args[0], ["bluetoothctl", "info", "78:87:12:ef:f5:05"])

    def test_bluetooth_battery_failure_does_not_break_status(self):
        with patch.object(hid_discovery, "bluetooth_address", return_value="78:87:12:ef:f5:05"), \
             patch.object(mouse.subprocess, "run", side_effect=OSError("bluetoothctl missing")):
            status = mouse.bluetooth_status("/dev/hidraw9")
        self.assertTrue(status["connected"])
        self.assertIsNone(status["battery"])

    def test_status_once_uses_bluetooth_without_opening_hidraw(self):
        expected = {"connected": True, "transport": "bluetooth", "battery": 83}
        with patch.object(cli.mouse, "find_hidraw", return_value="/dev/hidraw9"), \
             patch.object(cli.mouse, "is_bluetooth", return_value=True), \
             patch.object(cli.mouse, "bluetooth_status", return_value=expected) as status, \
             patch.object(cli.mouse, "open_device", side_effect=AssertionError("unexpected HID access")):
            self.assertEqual(cli.status_once(None), expected)
        status.assert_called_once_with("/dev/hidraw9")

    def test_bluetooth_polling_is_rejected_before_opening_hidraw(self):
        output = io.StringIO()
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw9"), \
             patch.object(mouse, "is_bluetooth", return_value=True), \
             patch.object(mouse, "open_device", side_effect=AssertionError("unexpected HID access")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["set-polling", "500"]), 2)
        self.assertEqual(json.loads(output.getvalue())["errorCode"], "bluetooth_polling_unsupported")

    def test_bluetooth_set_dpi_verifies_gatt_ack(self):
        output = io.StringIO()
        mock_result = {"dpi": 800, "stage": 2, "stages": [400, 800, 1600, 2400, 3200, 5000], "verified": True, "acknowledged": True}
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw9"), \
             patch.object(mouse, "is_bluetooth", return_value=True), \
             patch.object(mouse, "bluetooth_set_dpi", return_value=mock_result) as set_dpi, \
             patch.object(mouse, "open_device", side_effect=AssertionError("unexpected HID access")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["set-dpi", "800"]), 0)
        set_dpi.assert_called_once()
        self.assertTrue(json.loads(output.getvalue())["ok"])

    def test_bluetooth_set_lighting_verifies_gatt_ack(self):
        output = io.StringIO()
        mock_result = {"color": "#ff0000", "verified": True}
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw9"), \
             patch.object(mouse, "is_bluetooth", return_value=True), \
             patch.object(mouse, "bluetooth_set_lighting_color", return_value=mock_result) as set_color, \
             patch.object(mouse, "open_device", side_effect=AssertionError("unexpected HID access")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["set-light-color", "#ff0000"]), 0)
        set_color.assert_called_once()
        self.assertTrue(json.loads(output.getvalue())["ok"])

    def test_watch_interrupt_closes_device_without_traceback(self):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(mouse, "find_hidraw", return_value="/dev/hidraw2"), \
             patch.object(mouse, "is_bluetooth", return_value=False), \
             patch.object(mouse, "is_wired", return_value=False), \
             patch.object(mouse, "open_device", return_value=(42, "/dev/hidraw2")), \
             patch.object(cli, "load_cached_status", return_value={}), \
             patch.object(mouse, "protocol_lock", side_effect=contextlib.nullcontext), \
             patch.object(mouse, "drain_events", side_effect=KeyboardInterrupt), \
             patch.object(cli.os, "close") as close, \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(cli.main(["watch", "--debug"]), 130)
        close.assert_called_once_with(42)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(), "")

    def test_bluetooth_build_reports(self):
        dpi_report, stage, stages = mouse.bluetooth_build_dpi_report(1200)
        self.assertEqual(len(dpi_report), 56)
        self.assertEqual(dpi_report[0], 0x04)
        self.assertTrue(mouse.valid_dpi_report(dpi_report))
        self.assertEqual(stage, 2)
        self.assertEqual(stages[1], 1200)

        light_report = mouse.bluetooth_build_lighting_report(color="#0000ff", power="on")
        self.assertEqual(len(light_report), 15)
        self.assertEqual(light_report[0], 0x05)
        self.assertEqual(light_report[3], 0x10)
        self.assertEqual(light_report[6:9], bytes([0, 0, 255]))
        self.assertEqual(int.from_bytes(light_report[11:13], "big"), sum(light_report[3:11]))


if __name__ == "__main__":
    unittest.main()
