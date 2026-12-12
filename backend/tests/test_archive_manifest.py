# -*- coding: utf-8 -*-
"""The archive manifest: proving a folder came through a move or a copy intact."""

import importlib.util
import os
from pathlib import Path

import pytest

# a host-side script, kept to the standard library, so it isn't in the package
_spec = importlib.util.spec_from_file_location(
    "archive_manifest", Path(__file__).parents[1] / "scripts" / "archive_manifest.py"
)
manifest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(manifest)


def make_folder(root: Path, files: dict) -> Path:
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (1_000_000_000, 1_000_000_000))
    return root


def test_diff_reports_added_missing_and_changed_files(tmp_path):
    before = make_folder(tmp_path / "before", {"2001/02/a.jpg": b"a", "2001/02/b.jpg": b"b", "c.png": b"c"})
    after = make_folder(tmp_path / "after", {"2001/02/a.jpg": b"a", "c.png": b"C", "2001/03/d.jpg": b"d"})

    diff = manifest.diff(manifest.build(before), manifest.build(after))

    assert diff.added == ["2001/03/d.jpg"]
    assert diff.missing == ["2001/02/b.jpg"]
    assert diff.changed == ["c.png"]
    assert not diff.ok


def test_a_changed_mtime_alone_is_reported_but_passes(tmp_path):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a"})
    before = manifest.build(folder)
    os.utime(folder / "a.jpg", (2_000_000_000, 2_000_000_000))

    diff = manifest.diff(before, manifest.build(folder))

    assert diff.mtime_only == ["a.jpg"]
    assert diff.ok


def test_a_written_manifest_matches_its_folder(tmp_path):
    folder = make_folder(tmp_path / "archive", {"2001/02/01-02-03 04-05-06 0042.jpg": b"a", "b.png": b"b"})
    csv_path = tmp_path / "backup" / "manifest.csv"
    csv_path.parent.mkdir()

    manifest.write(manifest.build(folder), csv_path)
    diff = manifest.diff(manifest.load(csv_path), manifest.load(folder))

    assert diff.ok and diff.mtime_only == []
    assert sorted(manifest.read(csv_path)) == ["2001/02/01-02-03 04-05-06 0042.jpg", "b.png"]


def test_a_manifest_is_never_written_into_a_git_checkout(tmp_path):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a"})
    (tmp_path / "repo" / ".git").mkdir(parents=True)

    with pytest.raises(ValueError, match="git checkout"):
        manifest.check_output(tmp_path / "repo" / "notes" / "manifest.csv", folder)
    with pytest.raises(ValueError, match="inside"):
        manifest.check_output(folder / "manifest.csv", folder)
    manifest.check_output(tmp_path / "backup" / "manifest.csv", folder)
