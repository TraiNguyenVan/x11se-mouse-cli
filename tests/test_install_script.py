import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install.sh"


class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.app_dir = self.root / "share/x11se-mouse-cli"
        self.bin_dir = self.root / "bin"
        self.env = os.environ.copy()
        self.env["HOME"] = str(self.home)
        for name in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME",
                     "XDG_BIN_HOME", "X11SE_REF", "X11SE_DIR", "X11SE_BIN_DIR"):
            self.env.pop(name, None)

    def run_installer(self, *args, script=None, piped=False, input_text=None):
        if piped:
            command = ["bash", "-s", "--", *args]
        else:
            command = ["bash", str(script or INSTALLER), *args]
        return subprocess.run(
            command,
            input=input_text,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
            check=False,
        )

    def test_script_has_valid_syntax(self):
        result = subprocess.run(
            ["bash", "-n", str(INSTALLER)], capture_output=True, text=True, timeout=30, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_lists_supported_options(self):
        result = self.run_installer("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in ("--ref", "--dir", "--bin-dir", "--no-udev", "--no-deps",
                       "--dry-run", "--uninstall", "--purge"):
            self.assertIn(option, result.stdout)

    def test_unknown_option_fails_with_usage(self):
        result = self.run_installer("--bogus")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown option", result.stderr)
        self.assertIn("Usage:", result.stderr)

    def test_dry_run_plans_local_checkout_without_writing(self):
        result = self.run_installer(
            "--dry-run", "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run", result.stdout)
        self.assertIn(str(self.app_dir), result.stdout)
        self.assertIn(str(self.bin_dir / "x11se-mouse"), result.stdout)
        self.assertIn("local checkout", result.stdout)
        self.assertFalse(self.app_dir.exists())
        self.assertFalse(self.bin_dir.exists())

    def test_dry_run_without_checkout_plans_download(self):
        script = self.root / "install.sh"
        script.write_bytes(INSTALLER.read_bytes())
        result = self.run_installer(
            "--dry-run", "--ref", "v9.9.9", "--dir", str(self.app_dir),
            "--bin-dir", str(self.bin_dir), script=script,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codeload.github.com", result.stdout)
        self.assertIn("/v9.9.9", result.stdout)
        self.assertFalse(self.app_dir.exists())

    def test_piped_script_plans_download_without_checkout(self):
        result = self.run_installer(
            "--dry-run", "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir),
            piped=True, input_text=INSTALLER.read_text(),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Download:", result.stdout)
        self.assertFalse(self.app_dir.exists())

    def test_install_links_command_and_uninstall_removes_it(self):
        result = self.run_installer(
            "--no-udev", "--no-deps", "--yes",
            "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.app_dir / "x11se_mouse.py").is_file())
        self.assertTrue((self.app_dir / "bin/x11se-mouse").is_file())
        self.assertFalse((self.app_dir / ".git").exists())

        link = self.bin_dir / "x11se-mouse"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (self.app_dir / "bin/x11se-mouse").resolve())

        capabilities = subprocess.run(
            [str(link), "capabilities"],
            capture_output=True, text=True, env=self.env, timeout=60, check=False,
        )
        self.assertEqual(capabilities.returncode, 0, capabilities.stderr)
        self.assertEqual(json.loads(capabilities.stdout)["id"], "x11se")

        result = self.run_installer(
            "--no-udev", "--yes", "--uninstall",
            "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertFalse(self.app_dir.exists())

    def test_uninstall_keeps_directory_that_is_not_an_install(self):
        unrelated = self.app_dir / "notes.txt"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("keep me\n")
        result = self.run_installer(
            "--no-udev", "--yes", "--uninstall",
            "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(unrelated.is_file())
        self.assertIn("does not look like an X11SE install", result.stderr)

    def test_refuses_home_directory_as_app_dir(self):
        result = self.run_installer("--dry-run", "--dir", str(self.home),
                                    "--bin-dir", str(self.bin_dir))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("home directory", result.stderr)

    def test_refuses_app_dir_that_contains_the_checkout(self):
        result = self.run_installer(
            "--no-udev", "--no-deps", "--yes",
            "--dir", str(ROOT.parent), "--bin-dir", str(self.bin_dir),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot contain the source tree", result.stderr)
        self.assertTrue((ROOT / "bin/x11se-mouse").is_file())

    def test_uninstall_keeps_symlink_that_points_elsewhere(self):
        self.bin_dir.mkdir()
        target = self.root / "other/x11se-mouse"
        target.parent.mkdir()
        target.write_text("#!/bin/sh\n")
        link = self.bin_dir / "x11se-mouse"
        link.symlink_to(target)
        result = self.run_installer(
            "--no-udev", "--yes", "--uninstall",
            "--dir", str(self.app_dir), "--bin-dir", str(self.bin_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), target)


if __name__ == "__main__":
    unittest.main()
