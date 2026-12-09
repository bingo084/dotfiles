import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = """
desktop-tool = {
    note = "Use this for the desktop",
    addons = {
        desktop-addon = {},
        linux-headers.if_installed = "linux",
    },
}
niri.accept = ["niri-git"]
"""

FAKE_MANAGER = """
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["PKGS_TEST_ROOT"])
state = root / "installed.json"
installed = json.loads(state.read_text())
args = sys.argv[1:]
tool = Path(sys.argv[0]).name

if tool == "pacman" and args == ["-Q"]:
    for name, dependency in sorted(installed.items()):
        print(name, "1.0-1")
elif tool == "pacman" and args == ["-Qqe"]:
    for name, dependency in sorted(installed.items()):
        if not dependency:
            print(name)
elif tool == "pacman" and args == ["-Q", "python", "python-tomlkit"]:
    sys.exit(0 if all(name in installed for name in args[1:]) else 1)
elif tool == "sudo" and args == ["pacman", "-S", "--needed", "--noconfirm", "python", "python-tomlkit"]:
    installed.update({name: False for name in args[-2:]})
    state.write_text(json.dumps(installed))
elif tool == "paru" and args[:2] == ["-S", "--needed"]:
    targets = args[args.index("--") + 1:]
    with (root / "transactions").open("a") as log:
        print(" ".join(targets), file=log)
    if os.environ.get("PKGS_TEST_FAIL") in targets:
        sys.exit(42)
    installed.update({name: "--asdeps" in args for name in targets})
    state.write_text(json.dumps(installed))
else:
    sys.exit(f"Unexpected package manager command: {tool} {args}")
"""


class PkgsTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="packages-test-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.source = self.path / "source with 'spaces'"
        self.destination = self.path / "destination"
        self.manifest = self.source / ".packages" / "packages.toml"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(MANIFEST)
        self.destination.mkdir()
        self.installed = self.path / "installed.json"
        self.installed.write_text(json.dumps({
            "niri-git": False, "linux-headers": False,
            "unlisted-tool": False, "unlisted-library": True,
        }))
        self.log = self.path / "transactions"
        bin_dir = self.path / "bin"
        bin_dir.mkdir()
        for name in ("pacman", "paru", "sudo"):
            command = bin_dir / name
            command.write_text(f"#!{sys.executable}\n{FAKE_MANAGER}")
            command.chmod(0o755)
        self.env = os.environ | {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "PKGS_TEST_ROOT": str(self.path),
            "COLUMNS": "120",
        }

    def cli(self, *args):
        return subprocess.run(
            [ROOT / ".packages/pkgs", "--manifest", self.manifest, *args],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout

    def test_inventory_distinguishes_alternatives_inactive_entries_and_dependencies(self):
        self.assertEqual(self.cli("extras", "--names").splitlines(), ["unlisted-tool"])
        self.assertNotIn("Installed as", self.cli("extras").splitlines()[0])
        self.assertIn("Installed as", self.cli("extras", "--all").splitlines()[0])
        self.assertEqual(self.cli("extras", "--all", "--names").splitlines(),
                         ["unlisted-library", "unlisted-tool"])
        self.assertIn("inactive (requires installed package linux)", self.cli("extras", "--inactive"))
        listing = self.cli("list")
        self.assertNotIn("Installed package", listing.splitlines()[0])
        self.assertIn("Note", listing.splitlines()[0])
        self.assertIn("Use this for the desktop", listing)
        self.assertRegex(listing, r"niri → niri-git\s+installed\s+1.0-1")
        self.assertNotIn("linux-headers", self.cli("plan"))
        self.env["COLUMNS"] = "55"
        narrow_listing = self.cli("list")
        self.assertNotIn("Note", narrow_listing.splitlines()[0])
        self.assertNotIn("Use this for the desktop", narrow_listing)
        self.assertFalse(self.log.exists())

    def test_addons_follow_their_declared_owner(self):
        self.manifest.write_text(MANIFEST.replace(
            "desktop-tool = {\n", 'desktop-tool = {\n    if_installed = "desktop-gate",\n'
        ))
        self.assertIn("All active declarations are installed", self.cli("plan"))

        installed = json.loads(self.installed.read_text())
        installed["desktop-gate"] = False
        self.installed.write_text(json.dumps(installed))
        self.assertEqual(self.cli("plan").splitlines(), [
            "paru -S --needed -- desktop-tool",
            "paru -S --needed --asdeps -- desktop-addon",
        ])
        self.assertFalse(self.log.exists())

    def test_removing_a_package_declaration_also_removes_its_addons(self):
        self.manifest.write_text('niri.accept = ["niri-git"]\n')
        self.assertIn("All active declarations are installed", self.cli("plan"))
        self.assertNotIn("desktop-addon", self.cli("list", "--all"))
        self.assertFalse(self.log.exists())

    @unittest.skipUnless(shutil.which("chezmoi"), "chezmoi is required for the hook test")
    def test_hook_propagates_failure_and_retries_only_the_missing_batch(self):
        hook = Path(".chezmoiscripts/run_before_install_packages.sh.tmpl")
        after = self.source / hook.parent / "run_after_check.sh"
        after.parent.mkdir()
        after.write_text('#!/bin/sh\ntouch "$PKGS_TEST_ROOT/after"\n')
        shutil.copy2(ROOT / ".packages/pkgs", self.source / ".packages")
        shutil.copy2(ROOT / hook, self.source / hook)
        symlink = Path("private_dot_local/bin/symlink_pkgs.tmpl")
        (self.source / symlink.parent).mkdir(parents=True)
        shutil.copy2(ROOT / symlink, self.source / symlink)
        config = self.path / "config.toml"
        config.touch()
        command = [
            "chezmoi", "--config", config, "--source", self.source, "--destination", self.destination,
            "--cache", self.path / "cache", "--persistent-state", self.path / "state.boltdb",
            "--override-data", '{"chezmoi":{"os":"linux","osRelease":{"id":"arch"}}}', "apply",
        ]
        failed = subprocess.run(command, env=self.env | {"PKGS_TEST_FAIL": "desktop-addon"},
                                text=True, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("paru failed with exit status 42", failed.stderr)
        self.assertIn("python-tomlkit", json.loads(self.installed.read_text()))
        self.assertFalse((self.path / "after").exists())
        self.assertEqual(self.log.read_text().splitlines(), ["desktop-tool", "desktop-addon"])

        retried = subprocess.run(command, env=self.env, text=True, capture_output=True)
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertTrue((self.path / "after").exists())
        cli = self.destination / ".local/bin/pkgs"
        result = subprocess.check_output([cli, "plan"], text=True, env=self.env)
        self.assertIn("All active declarations are installed", result)
        self.assertTrue(json.loads(self.installed.read_text())["desktop-addon"])

        subprocess.run(command, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.log.read_text().splitlines(),
                         ["desktop-tool", "desktop-addon", "desktop-addon"])


if __name__ == "__main__":
    unittest.main()
