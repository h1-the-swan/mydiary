#!/usr/bin/env python3
"""List the package versions that changed in poetry.lock and package-lock.json.

usage: scripts/lock-diff.py [BASE]

Compares the files in this checkout with BASE, a git ref (default: HEAD).
Also warns about packages that poetry.lock holds at more than one version.
"""

import json
import subprocess
import sys
import tomllib
from collections import defaultdict
from pathlib import Path


def poetry_versions(text):
    versions = defaultdict(set)
    for package in tomllib.loads(text).get("package", []):
        versions[package["name"]].add(package["version"])
    return versions


def npm_versions(text):
    """Keyed by install path, since npm can nest several copies of a package."""
    versions = defaultdict(set)
    for path, package in json.loads(text).get("packages", {}).items():
        if path and "version" in package:
            versions[path.removeprefix("node_modules/")].add(package["version"])
    return versions


LOCKS = {
    "backend/poetry.lock": poetry_versions,
    "mydiary-vuetify/package-lock.json": npm_versions,
}


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout


def show(versions):
    return ", ".join(sorted(versions)) or "(none)"


def main():
    if len(sys.argv) > 2 or sys.argv[1:] in (["-h"], ["--help"]):
        sys.exit(__doc__.strip())
    base = sys.argv[1] if len(sys.argv) == 2 else "HEAD"
    root = Path(git("rev-parse", "--show-toplevel").strip())

    for path, parse in LOCKS.items():
        try:
            old = parse(git("show", f"{base}:{path}"))
        except subprocess.CalledProcessError as error:
            sys.exit(error.stderr.strip())
        new = parse((root / path).read_text())

        changed = [n for n in sorted({*old, *new}) if old.get(n) != new.get(n)]
        print(f"{path}: {len(changed)} changed since {base}")
        for name in changed:
            print(f"  {name}: {show(old.get(name, ()))} -> {show(new.get(name, ()))}")

        if parse is poetry_versions:
            for name, versions in sorted(new.items()):
                if len(versions) > 1:
                    print(f"  WARNING {name} is locked at {show(versions)}")


if __name__ == "__main__":
    main()
