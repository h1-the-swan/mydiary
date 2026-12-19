# -*- coding: utf-8 -*-

DESCRIPTION = """Write a manifest of a folder, or compare two, for the photo archive move (docs/archive-move.md).

  write FOLDER -o OUT.csv   one row per file: relative path, size, sha256, mtime (ns)
  diff A B                  A and B are each a folder or a manifest CSV

`diff` lists files added, missing, changed (size or sha256) and unreadable, and
exits non-zero if there are any. It also lists files whose mtime alone changed,
which doesn't fail it.

A file that can't be read goes into the manifest with an
empty sha256, and the rest are still hashed. `write` lists such files and exits
non-zero. `diff` calls a file unreadable if either side has no sha256 for it,
since its contents were never compared, unless its size shows it changed. A folder that can't be listed stops the
run.

`write` won't replace an existing manifest, since a second run can
fail to read files that the first run hashed.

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
    size: int  # -1 if even the size couldn't be read
    sha256: str  # empty if the file couldn't be read
    mtime_ns: int


Manifest = Dict[str, Entry]  # by path relative to the folder, with "/" separators


@dataclass
class Diff:
    added: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    changed: List[str] = field(default_factory=list)
    unreadable: List[str] = field(default_factory=list)  # no hash on one side or both
    mtime_only: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.added or self.missing or self.changed or self.unreadable)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _raise(error: OSError) -> None:
    raise error


def build(folder: Path, progress=None) -> Manifest:
    """Every file under `folder`. Symlinked folders aren't followed; a symlinked
    file is recorded as its target. A file that can't be read gets an empty
    sha256."""
    folder = Path(folder)
    result: Manifest = {}
    # without onerror, os.walk skips a folder it can't list and says nothing
    for dirpath, dirnames, filenames in os.walk(folder, onerror=_raise):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            size, sha256, mtime_ns = -1, "", 0
            try:
                stat = path.stat()
                size, mtime_ns = stat.st_size, stat.st_mtime_ns
                sha256 = sha256_of(path)
            except OSError as e:
                print(f"  can't read {path}: {e.strerror}", file=sys.stderr)
            result[path.relative_to(folder).as_posix()] = Entry(size, sha256, mtime_ns)
            if progress is not None:
                progress(len(result))
    return result


def unreadable(m: Manifest) -> List[str]:
    return sorted(path for path, e in m.items() if not e.sha256)


def write(m: Manifest, out: Path) -> None:
    # renamed into place once complete, so a failed write leaves no partial manifest
    partial = out.with_name(out.name + ".partial")
    # surrogateescape round-trips filenames that aren't valid UTF-8
    with open(partial, "w", newline="", encoding="utf-8", errors="surrogateescape") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for path, e in sorted(m.items()):
            w.writerow([path, e.size, e.sha256, e.mtime_ns])
    os.replace(partial, out)


def read(csv_path: Path) -> Manifest:
    with open(csv_path, newline="", encoding="utf-8", errors="surrogateescape") as f:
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
        elif a.size != b.size and min(a.size, b.size) >= 0:
            d.changed.append(path)  # known even when the contents couldn't be read
        elif not (a.sha256 and b.sha256):
            d.unreadable.append(path)
        elif a.sha256 != b.sha256:
            d.changed.append(path)
        elif a.mtime_ns != b.mtime_ns:
            d.mtime_only.append(path)
    return d


def inside_git_checkout(path: Path) -> bool:
    return any((p / ".git").exists() for p in [path, *path.parents])


def check_output(out: Path, folder: Path) -> None:
    """Refuse an output path that exists, has no folder to go in, is in a git
    checkout, or is inside the folder itself."""
    out = out.resolve()
    if out.exists():
        raise ValueError(f"{out} already exists; write the new manifest to another name")
    if inside_git_checkout(out.parent):
        raise ValueError(f"{out} is inside a git checkout; write manifests to the backup folder")
    if out.is_relative_to(Path(folder).resolve()):
        raise ValueError(f"{out} is inside {folder}, which the manifest would then list")
    if not out.parent.is_dir():
        raise ValueError(f"{out.parent} isn't a folder; create it first")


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
        print(f"{len(m)} files, {sum(max(e.size, 0) for e in m.values())} bytes -> {out}")
        bad = unreadable(m)
        if bad:
            print(f"unreadable: {len(bad)}")
            for p in bad:
                print(f"    {p}")
        return 1 if bad else 0
    d = diff(load(Path(args.a), _progress), load(Path(args.b), _progress))
    for label, paths in [
        ("added", d.added),
        ("missing", d.missing),
        ("changed", d.changed),
        ("unreadable", d.unreadable),
        ("mtime only", d.mtime_only),
    ]:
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
    sys.stdout.reconfigure(errors="backslashreplace")  # filenames that aren't valid UTF-8
    sys.exit(main(parse_args()))
