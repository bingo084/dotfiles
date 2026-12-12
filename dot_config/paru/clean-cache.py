"""Keep two Paru package versions and prune superseded source archives."""

import argparse
import os
from pathlib import Path
import re
import stat
import subprocess


CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "paru/clone"
ARCHIVES = (
    ".deb", ".rpm", ".zip", ".tgz", ".tar.gz", ".tar.xz", ".tar.bz2",
    ".tar.zst", ".7z", ".AppImage",
)


def busy():
    result = subprocess.run(["pgrep", "-x", "paru|pacman|makepkg|paccache"], stdout=subprocess.DEVNULL)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0 or Path("/var/lib/pacman/db.lck").exists()


def git(repo, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", repo, *args], text=True)


def sources(lines):
    # Read .SRCINFO as data. Never source a PKGBUILD during cleanup.
    names = set()
    for line in lines:
        match = re.match(r"\s*source(?:_\w+)?\s*=\s*(.+)", line)
        if match:
            filename, alias, _ = match[1].strip().partition("::")
            if not alias:
                filename = filename.split("#")[0].split("?")[0].rsplit("/", 1)[-1]
            names.add(filename)
    return names


def old_downloads(repo, files):
    archives = {f for f in files if f.endswith(ARCHIVES) and ".pkg.tar." not in f}
    if not archives or git(repo, "status", "--porcelain", "--untracked-files=no"):
        return set()
    history = git(repo, "log", "--format=", "--no-ext-diff", "-p", "--", ".SRCINFO")
    removed = sources(line[1:] for line in history.splitlines() if line.startswith("-"))
    return archives & removed


def is_clone(path):
    return (
        not path.is_symlink() and path.is_dir()
        and not (path / ".git").is_symlink() and (path / ".git").is_dir()
        and not (path / ".SRCINFO").is_symlink() and (path / ".SRCINFO").is_file()
    )


def candidates():
    repos = [d for d in CACHE.iterdir() if is_clone(d)]
    # Without -c, paccache would fall back to the system package cache.
    if not repos:
        return
    args = [arg for d in repos for arg in ("-c", d)]
    preview = subprocess.check_output(["paccache", "-dvvk2", "--nocolor", *args], text=True)
    obsolete = set(preview.splitlines())
    installed = {}
    for line in subprocess.check_output(["pacman", "-Q"], text=True).splitlines():
        name, version = line.split()
        installed[name] = version.split(":")[-1]

    for repo in repos:
        untracked = git(repo, "ls-files", "--others", "--directory", "-z").split("\0")
        current = sources((repo / ".SRCINFO").read_text().splitlines())
        files = {f for f in untracked if f and "/" not in f} - current
        downloads = old_downloads(repo, files) if current else set()
        for name in sorted(files):
            path = repo / name
            if name not in downloads:
                if not name.endswith(".pkg.tar.zst") or str(path) not in obsolete:
                    continue
                parts = name.rsplit("-", 3)
                if len(parts) != 4:
                    continue
                pkg, version, release, _ = parts
                if installed.get(pkg) == f"{version}-{release}":
                    continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                yield path, info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="delete listed files (default: preview)")
    args = parser.parse_args()
    if not CACHE.is_dir() or CACHE.is_symlink() or busy():
        print("Skipped: cache unavailable or package manager busy.")
        return
    plan = dict(candidates())
    if args.apply and busy():
        print("Skipped: package manager busy.")
        return
    for path, info in plan.items():
        if args.apply:
            if path.parent.is_symlink() or path.lstat() != info:
                raise SystemExit(f"Cache changed during cleanup: {path}")
            path.unlink()
        print(path)
    size = sum(info.st_size for info in plan.values())
    print(f"{'Removed' if args.apply else 'Would remove'} {len(plan)} files ({size / 2**20:.1f} MiB).")


if __name__ == "__main__":
    main()
