# -*- coding: utf-8 -*-
"""The archive manifest: proving a folder came through a move or a copy intact."""

import argparse
import errno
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
    (tmp_path / "backup").mkdir()
    manifest.check_output(tmp_path / "backup" / "manifest.csv", folder)


@pytest.fixture
def unreadable_files(monkeypatch):
    """Files named in the returned set fail to read."""
    names = set()
    real = manifest.sha256_of

    def sha256_of(path):
        if path.name in names:
            raise OSError(errno.EIO, "Input/output error")
        return real(path)

    monkeypatch.setattr(manifest, "sha256_of", sha256_of)
    return names


def test_an_unreadable_file_is_recorded_and_the_rest_still_hashed(tmp_path, unreadable_files):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a", "b.mov": b"bb", "c.jpg": b"c"})
    unreadable_files.add("b.mov")
    csv_path = tmp_path / "manifest.csv"

    manifest.write(manifest.build(folder), csv_path)
    m = manifest.read(csv_path)

    assert list(m) == ["a.jpg", "b.mov", "c.jpg"]
    assert manifest.unreadable(m) == ["b.mov"]
    assert m["b.mov"].size == 2


def test_diff_fails_on_a_file_it_could_not_compare(tmp_path, unreadable_files):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a", "b.mov": b"bb"})
    readable = manifest.build(folder)
    unreadable_files.add("b.mov")
    damaged = manifest.build(folder)

    for diff in (manifest.diff(damaged, readable), manifest.diff(readable, damaged), manifest.diff(damaged, damaged)):
        assert diff.unreadable == ["b.mov"]
        assert not diff.ok


def test_the_diff_command_names_the_unreadable_file_and_exits_non_zero(tmp_path, unreadable_files, capsys):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a", "b.mov": b"bb"})
    out = tmp_path / "manifest.csv"
    manifest.write(manifest.build(folder), out)
    args = argparse.Namespace(command="diff", a=str(out), b=str(folder))

    assert manifest.main(args) == 0
    capsys.readouterr()
    unreadable_files.add("b.mov")

    assert manifest.main(args) == 1
    assert "unreadable: 1\n    b.mov" in capsys.readouterr().out


def test_a_file_whose_size_cannot_be_read_is_recorded_as_unreadable(tmp_path):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a"})
    (folder / "b.jpg").symlink_to(tmp_path / "gone.jpg")

    m = manifest.build(folder)

    assert manifest.unreadable(m) == ["b.jpg"]
    assert m["a.jpg"].sha256


def test_write_refuses_to_replace_a_manifest(tmp_path):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a"})
    out = tmp_path / "manifest.csv"
    out.write_text("the first run's hashes")

    assert manifest.main(argparse.Namespace(command="write", folder=str(folder), output=str(out))) == 2
    assert out.read_text() == "the first run's hashes"


def test_write_keeps_the_manifest_but_exits_non_zero_when_a_file_is_unreadable(tmp_path, unreadable_files, capsys):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a", "b.mov": b"bb"})
    unreadable_files.add("b.mov")
    out = tmp_path / "manifest.csv"

    code = manifest.main(argparse.Namespace(command="write", folder=str(folder), output=str(out)))

    assert code == 1
    assert len(manifest.read(out)) == 2
    assert "b.mov" in capsys.readouterr().out


def test_a_folder_that_cannot_be_listed_stops_the_manifest(tmp_path, monkeypatch):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a", "2001/b.jpg": b"b"})
    real = os.scandir

    def scandir(path):
        if Path(path).name == "2001":
            raise OSError(errno.EIO, "Input/output error")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    with pytest.raises(OSError):
        manifest.build(folder)


def test_write_refuses_a_missing_output_folder_before_hashing(tmp_path, monkeypatch):
    folder = make_folder(tmp_path / "archive", {"a.jpg": b"a"})
    monkeypatch.setattr(manifest, "build", lambda *a: pytest.fail("hashed the folder first"))

    args = argparse.Namespace(command="write", folder=str(folder), output=str(tmp_path / "gone" / "m.csv"))

    assert manifest.main(args) == 2


def test_a_filename_that_is_not_utf8_survives_the_manifest(tmp_path):
    folder = make_folder(tmp_path / "archive", {os.fsdecode(b"caf\xe9.jpg"): b"a"})
    out = tmp_path / "manifest.csv"

    manifest.write(manifest.build(folder), out)

    assert manifest.read(out) == manifest.build(folder)


def test_a_failed_write_leaves_no_manifest(tmp_path):
    out = tmp_path / "manifest.csv"

    with pytest.raises(AttributeError):
        manifest.write({"a.jpg": None}, out)

    assert not out.exists()


def test_an_unreadable_file_whose_size_changed_counts_as_changed():
    before = {"a.jpg": manifest.Entry(2, "", 0), "b.jpg": manifest.Entry(-1, "", 0)}
    after = {"a.jpg": manifest.Entry(0, "", 0), "b.jpg": manifest.Entry(2, "x", 0)}

    d = manifest.diff(before, after)

    assert d.changed == ["a.jpg"]
    assert d.unreadable == ["b.jpg"]
