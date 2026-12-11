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
elif tool == "pacman" and args == ["-Qqd"]:
    for name, dependency in sorted(installed.items()):
        if dependency:
            print(name)
elif tool == "pacman" and args == ["-Q", "python", "python-tomlkit"]:
    sys.exit(0 if all(name in installed for name in args[1:]) else 1)
elif tool == "pacman" and args == ["-Si", "paru"]:
    sys.exit(1 if os.environ.get("PKGS_TEST_NO_PARU_IN_REPOS") else 0)
elif tool == "pacman" and args == ["-Sl"]:
    if os.environ.get("PKGS_TEST_NO_SYNC_DATABASES"):
        sys.exit(1)
    print("extra desktop-tool 1.0-1")
    print("core linux-headers 1.0-1 [installed]")
    print("extra niri 1.0-1")
    print("extra unlisted-tool 1.0-1 [installed]")
elif tool == "sudo" and args == ["pacman", "-S", "--needed", "--noconfirm", "python", "python-tomlkit"]:
    installed.update({name: False for name in args[-2:]})
    state.write_text(json.dumps(installed))
elif tool == "sudo" and args == ["pacman", "-S", "--needed", "paru"]:
    installed["paru"] = False
    state.write_text(json.dumps(installed))
    paru = Path(__file__).with_name("paru")
    paru.write_bytes(Path(__file__).read_bytes())
    paru.chmod(0o755)
elif tool == "sudo" and args[:4] == ["pacman", "-D", "--asexplicit", "--"]:
    for name in args[4:]:
        if not installed[name]:
            sys.exit(f"{name} is already explicit")
        installed[name] = False
    state.write_text(json.dumps(installed))
elif tool == "paru" and args[:2] == ["-S", "--needed"]:
    targets = args[args.index("--") + 1:]
    with (root / "transactions").open("a") as log:
        print(" ".join(targets), file=log)
    if os.environ.get("PKGS_TEST_FAIL") in targets:
        sys.exit(42)
    installed.update({name: "--asdeps" in args for name in targets if name != os.environ.get("PKGS_TEST_SKIP")})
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
        self.assertEqual(self.cli("unmanaged", "--names").splitlines(),
                         ["linux-headers", "unlisted-tool"])
        unmanaged = self.cli("unmanaged")
        self.assertNotIn("Installed as", unmanaged.splitlines()[0])
        self.assertNotIn("Manifest", unmanaged.splitlines()[0])
        self.assertRegex(unmanaged, r"unlisted-tool\s+1.0-1\s+extra\n")
        self.assertRegex(unmanaged, r"linux-headers\s+1.0-1\s+core\n")
        all_unmanaged = self.cli("unmanaged", "--all")
        self.assertIn("Installed as", all_unmanaged.splitlines()[0])
        self.assertNotIn("Manifest", all_unmanaged.splitlines()[0])
        self.assertRegex(all_unmanaged, r"unlisted-library\s+1.0-1\s+dependency\s+foreign\n")
        all_names = self.cli("unmanaged", "--all", "--names")
        self.assertEqual(all_names.splitlines(),
                         ["linux-headers", "unlisted-library", "unlisted-tool"])
        self.assertEqual(self.cli("extras", "--all", "--names"), all_names)
        listing = self.cli("list")
        self.assertNotIn("Installed package", listing.splitlines()[0])
        self.assertNotIn("Installed as", listing.splitlines()[0])
        self.assertIn("Note", listing.splitlines()[0])
        self.assertIn("Use this for the desktop", listing)
        self.assertRegex(listing, r"desktop-tool[^\n]*\n  ├─ desktop-addon[^\n]*\n  └─ linux-headers")
        self.assertRegex(listing, r"niri → niri-git\s+installed\s+1.0-1\s+foreign")
        self.assertRegex(listing, r"linux-headers\s+inactive\s+1.0-1")
        self.assertNotIn("requires installed package linux", listing)
        status = self.cli("status")
        self.assertIn("2 unmanaged (explicit)", status)
        self.assertIn("2 foreign", status)
        self.assertNotIn("linux-headers", self.cli("plan"))
        self.env["COLUMNS"] = "45"
        narrow_listing = self.cli("list")
        self.assertNotIn("Note", narrow_listing.splitlines()[0])
        self.assertNotIn("Use this for the desktop", narrow_listing)
        self.assertFalse(self.log.exists())

    def test_list_filters_notes_even_when_hidden_and_matches_aliases(self):
        self.env["COLUMNS"] = "45"
        listing = self.cli("list", "USE THIS")
        self.assertIn("desktop-tool", listing)
        self.assertNotIn("desktop-addon", listing)
        self.assertNotIn("Note", listing.splitlines()[0])
        self.env["COLUMNS"] = "120"
        alternative = self.cli("list", "niri-git")
        self.assertIn("niri → niri-git", alternative)
        self.assertNotIn("Note", alternative.splitlines()[0])
        self.assertIn("No declarations match", self.cli("list", "unknown"))
        self.assertRegex(self.cli("list", "linux"), r"linux-headers \(addon of desktop-tool\)\s+inactive")

    def test_inventory_remains_available_without_sync_databases(self):
        self.env["PKGS_TEST_NO_SYNC_DATABASES"] = "1"
        self.assertRegex(self.cli("list", "niri"), r"1.0-1\s+unknown")
        self.assertRegex(self.cli("unmanaged"), r"unlisted-tool\s+1.0-1\s+unknown")
        self.assertNotIn("foreign", self.cli("status"))

    def test_show_includes_package_details_and_local_repository(self):
        tool = self.cli("show", "desktop-tool")
        self.assertRegex(tool, r"Repository\s+extra")
        self.assertRegex(tool, r"Addons\s+desktop-addon, linux-headers")
        self.assertRegex(tool, r"Note\s+Use this for the desktop")
        addon = self.cli("show", "linux-headers")
        self.assertRegex(addon, r"Addon of\s+desktop-tool")
        self.assertRegex(addon, r"Requires installed\s+linux")
        self.assertRegex(addon, r"Status\s+inactive \(requires installed package linux\)")
        alternative = self.cli("show", "niri-git")
        self.assertRegex(alternative, r"Package\s+niri → niri-git\n")
        self.assertNotIn("Accepts", alternative)
        self.assertNotIn("Installed as", alternative)
        self.assertRegex(alternative, r"Repository\s+foreign")
        self.manifest.write_text(MANIFEST.replace('["niri-git"]', '["niri-git", "niri-alt"]'))
        self.assertRegex(self.cli("show", "niri"), r"Accepts\s+niri-git, niri-alt")
        self.assertRegex(self.cli("show", "unlisted-tool"), r"Manifest\s+unlisted")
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
            "paru -S --needed -- desktop-tool desktop-addon",
        ])
        self.assertFalse(self.log.exists())

    def test_apply_marks_only_active_declarations_explicit_without_reinstalling(self):
        installed = json.loads(self.installed.read_text())
        installed.update({
            "desktop-tool": False, "desktop-addon": True,
            "niri-git": True, "linux-headers": True,
        })
        self.installed.write_text(json.dumps(installed))
        self.assertEqual(self.cli("unmanaged", "--names").splitlines(), ["unlisted-tool"])
        self.assertIn("linux-headers", self.cli("unmanaged", "--all", "--names").splitlines())
        self.assertEqual(self.cli("plan").splitlines(), [
            "sudo pacman -D --asexplicit -- desktop-addon niri-git",
        ])

        self.cli("apply")

        installed["desktop-addon"] = False
        installed["niri-git"] = False
        self.assertEqual(json.loads(self.installed.read_text()), installed)
        self.assertFalse(self.log.exists())
        self.assertIn("All active declarations are installed", self.cli("plan"))

        installed["linux"] = False
        self.installed.write_text(json.dumps(installed))
        self.assertNotIn("linux-headers", self.cli("unmanaged", "--all", "--names").splitlines())
        self.assertEqual(self.cli("plan").splitlines(), [
            "sudo pacman -D --asexplicit -- linux-headers",
        ])

        self.cli("apply")

        installed["linux-headers"] = False
        self.assertEqual(json.loads(self.installed.read_text()), installed)
        self.assertFalse(self.log.exists())

    def test_plan_and_apply_recheck_conditions_after_each_installation_batch(self):
        self.manifest.write_text('''
foundation.addons.helper.if_installed = "middle"
middle.if_installed = "foundation"
final.if_installed = "helper"
blocked.if_installed = "absent"
''')

        batches = ["foundation", "middle", "helper", "final"]
        before = self.installed.read_bytes()
        self.assertEqual(self.cli("plan").splitlines(), [
            f"paru -S --needed -- {package}" for package in batches
        ])
        self.assertEqual(self.installed.read_bytes(), before)
        self.assertFalse(self.log.exists())

        self.cli("apply")

        self.assertEqual(self.log.read_text().splitlines(), batches)
        installed = json.loads(self.installed.read_text())
        self.assertFalse(installed["helper"])
        self.assertFalse(installed["final"])
        self.assertNotIn("blocked", installed)
        self.assertIn("All active declarations are installed", self.cli("plan"))

    def test_plan_includes_paru_bootstrap_and_reevaluates_its_prerequisites(self):
        self.env["PATH"] = str(self.path / "bin")
        paru = self.path / "bin" / "paru"
        paru.unlink()
        self.manifest.write_text('paru = {}\nhelper.if_installed = "paru"\n')
        before = self.installed.read_bytes()

        self.env["PKGS_TEST_NO_PARU_IN_REPOS"] = "1"
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.cli("plan")
        self.assertIn("paru is required", failure.exception.stderr)
        del self.env["PKGS_TEST_NO_PARU_IN_REPOS"]

        self.assertEqual(self.cli("plan").splitlines(), [
            "sudo pacman -S --needed paru",
            "paru -S --needed -- helper",
        ])
        self.assertFalse(paru.exists())
        self.assertEqual(self.installed.read_bytes(), before)
        self.assertFalse(self.log.exists())

        self.cli("apply")

        self.assertTrue(paru.exists())
        self.assertEqual(self.log.read_text().splitlines(), ["helper"])
        self.assertIn("All active declarations are installed", self.cli("plan"))

    def test_apply_stops_if_an_installation_leaves_a_target_missing(self):
        self.manifest.write_text("missing-tool = {}\n")
        self.env["PKGS_TEST_SKIP"] = "missing-tool"

        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.cli("apply")

        self.assertIn("still missing after installation: missing-tool", failure.exception.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["missing-tool"])

    def test_removing_a_package_declaration_also_removes_its_addons(self):
        self.assertIn("-desktop-tool = {", self.cli("remove", "desktop-tool"))
        self.assertEqual(self.manifest.read_text().strip(), 'niri.accept = ["niri-git"]')
        self.assertIn("All active declarations are installed", self.cli("plan"))
        self.assertNotIn("desktop-addon", self.cli("list"))
        self.assertFalse(self.log.exists())

    def test_add_inserts_by_name_and_preserves_comments_and_existing_packages(self):
        source = '#:schema ./packages.schema.json\n\n# Desktop tools\n' + MANIFEST.lstrip()
        self.manifest.write_text(source)
        self.manifest.chmod(0o640)
        installed_before = self.installed.read_bytes()
        self.assertIn("+abc = {}", self.cli("add", "abc"))
        expected = source.replace("# Desktop tools", "abc = {}\n# Desktop tools")
        self.assertEqual(self.manifest.read_text(), expected)
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.installed.read_bytes(), installed_before)

        for name in ("abc", "desktop-addon", "niri-git"):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                self.cli("add", name)
            self.assertIn("already declared", failure.exception.stderr)
        self.assertEqual(self.manifest.read_text(), expected)

        note_entry = r'"abc.tool".note = "用途：\"预览\""'
        self.assertIn(f"+{note_entry}", self.cli("add", "abc.tool", "--note", '用途："预览"'))
        self.assertEqual(self.manifest.read_text(), expected.replace("# Desktop tools",
                                                                    f"{note_entry}\n# Desktop tools"))
        self.assertIn('用途："预览"', self.cli("list"))

    def test_removing_the_last_dotted_addon_preserves_its_owner(self):
        self.manifest.write_text("desktop-tool.addons.desktop-addon = {}\n" +
                                 'niri.accept = ["niri-git"]\n')
        self.assertIn("+desktop-tool = {}", self.cli("remove", "desktop-addon"))
        self.assertEqual(self.manifest.read_text(), 'desktop-tool = {}\nniri.accept = ["niri-git"]\n')
        self.assertFalse(self.log.exists())

    @unittest.skipUnless(shutil.which("chezmoi"), "chezmoi is required for the hook test")
    def test_hook_propagates_failure_and_retries_only_the_missing_batch(self):
        self.manifest.write_text(MANIFEST.replace(
            "desktop-addon = {}", 'desktop-addon.if_installed = "desktop-tool"'
        ))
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
        self.assertFalse(json.loads(self.installed.read_text())["desktop-addon"])

        subprocess.run(command, env=self.env, check=True, capture_output=True)
        self.assertEqual(self.log.read_text().splitlines(),
                         ["desktop-tool", "desktop-addon", "desktop-addon"])


if __name__ == "__main__":
    unittest.main()
