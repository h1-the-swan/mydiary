# -*- coding: utf-8 -*-

DESCRIPTION = """Write a manifest of a folder, or compare two, for the photo archive move (docs/archive-move.md).

  write FOLDER -o OUT.csv   one row per file: relative path, size, sha256, mtime (ns)
  diff A B                  A and B are each a folder or a manifest CSV

`diff` lists files added, missing and changed (size or sha256), and those whose
mtime alone changed, and exits non-zero if anything was added, missing or
changed. A changed mtime alone is reported but doesn't fail it.

It runs on the host, where the archive is, so it uses only the standard
library. Manifests list the archive's filenames, which carry capture times, so
`write` refuses to put one inside a git checkout: they go in the backup folder."""

import argparse
import csv
import hashlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

FIELDS = ["path", "size", "sha256", "mtime_ns"]


@dataclass(frozen=True)
class Entry:
    size: int
    sha256: str
    mtime_ns: int


Manifest = Dict[str, Entry]  # by path relative to the folder, with "/" separators


@dataclass
class Diff:
    added: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    changed: List[str] = field(default_factory=list)
    mtime_only: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.added or self.missing or self.changed)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def build(folder: Path, progress=None) -> Manifest:
    """Every file under `folder`. Symlinked folders aren't followed; a symlinked
    file is recorded as its target."""
    folder = Path(folder)
    result: Manifest = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            stat = path.stat()
            result[path.relative_to(folder).as_posix()] = Entry(stat.st_size, sha256_of(path), stat.st_mtime_ns)
            if progress is not None:
                progress(len(result))
    return result


def write(m: Manifest, out: Path) -> None:
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for path, e in sorted(m.items()):
            w.writerow([path, e.size, e.sha256, e.mtime_ns])


def read(csv_path: Path) -> Manifest:
    with open(csv_path, newline="", encoding="utf-8") as f:
        return {
            row["path"]: Entry(int(row["size"]), row["sha256"], int(row["mtime_ns"]))
            for row in csv.DictReader(f)
        }


def diff(before: Manifest, after: Manifest) -> Diff:
    d = Diff()
    for path in sorted(before.keys() | after.keys()):
        a, b = before.get(path), after.get(path)
        if a is None:
            d.added.append(path)
        elif b is None:
            d.missing.append(path)
        elif (a.size, a.sha256) != (b.size, b.sha256):
            d.changed.append(path)
        elif a.mtime_ns != b.mtime_ns:
            d.mtime_only.append(path)
    return d


def inside_git_checkout(path: Path) -> bool:
    return any((p / ".git").exists() for p in [path, *path.parents])


def check_output(out: Path, folder: Path) -> None:
    """Refuse an output path in a git checkout, or inside the folder itself."""
    out = out.resolve()
    if inside_git_checkout(out.parent):
        raise ValueError(f"{out} is inside a git checkout; write manifests to the backup folder")
    if out.is_relative_to(Path(folder).resolve()):
        raise ValueError(f"{out} is inside {folder}, which the manifest would then list")


def load(side: Path, progress=None) -> Manifest:
    return build(side, progress) if side.is_dir() else read(side)


def _progress(n: int) -> None:
    if n % 1000 == 0:
        print(f"  {n} files", file=sys.stderr)


def main(args) -> int:
    if args.command == "write":
        folder, out = Path(args.folder), Path(args.output)
        try:
            check_output(out, folder)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        m = build(folder, _progress)
        write(m, out)
        print(f"{len(m)} files, {sum(e.size for e in m.values())} bytes -> {out}")
        return 0
    d = diff(load(Path(args.a), _progress), load(Path(args.b), _progress))
    for label, paths in [("added", d.added), ("missing", d.missing), ("changed", d.changed), ("mtime only", d.mtime_only)]:
        print(f"{label}: {len(paths)}")
        for p in paths:
            print(f"    {p}")
    return 0 if d.ok else 1


def parse_args():
    parser = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    w = sub.add_parser("write", help="write a folder's manifest")
    w.add_argument("folder")
    w.add_argument("-o", "--output", required=True, help="the CSV to write, in the backup folder")
    d = sub.add_parser("diff", help="compare two folders or manifests")
    d.add_argument("a", help="before: a folder or a manifest CSV")
    d.add_argument("b", help="after: a folder or a manifest CSV")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main(parse_args()))
