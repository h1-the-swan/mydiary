# -*- coding: utf-8 -*-
"""The id remap: giving each existing image row its Immich asset id and kind."""

import io
from dataclasses import replace
from datetime import datetime
from typing import Dict
from urllib.parse import unquote

import pytest
from sqlmodel import Session, select

from mydiary.immich_remap import UPLOADS_ALBUM, refresh_capture_times, remap, run
from mydiary.models import MyDiaryImage
from mydiary.photo_source import PhotoKind

from tests.fake_immich import FakeImmich, generated_image

LIBRARY_ID = "11b00000-0000-4000-8000-000000000002"
# made-up archive names, in the Nextcloud auto-upload pattern
IPHONE_PATHS = [
    "H1phone_sync/2001/02/01-02-03%2004-05-06%200001.jpg",
    "H1phone_sync/2001/02/01-02-03%2009-10-11%200002.jpg",
    "H1phone_sync/2001/03/01-03-04%2012-00-00%200003.png",
]
UPLOAD_PATHS = [
    "mydiary_uploads/2001/02/first%20upload.jpg",
    "mydiary_uploads/2001/03/second.jpg",
]


class FakeOriginals:
    """Upload originals by their Nextcloud path."""

    def __init__(self, files: Dict[str, bytes]) -> None:
        self.files = files

    def fetch(self, nextcloud_path: str) -> bytes:
        return self.files[nextcloud_path]


def container_path(nextcloud_path: str) -> str:
    """Where the archive's external library sees an `H1phone_sync/` file."""
    return "/mnt/nextcloud-photos/" + unquote(nextcloud_path.split("/", 1)[1])


def archive_asset(immich: FakeImmich, nextcloud_path: str):
    path = container_path(nextcloud_path)
    return immich.add(
        original_path=path,
        original_filename=path.rsplit("/", 1)[1],
        library_id=LIBRARY_ID,
        local_capture_time=datetime(2001, 2, 3, 4, 5, 6),
    )


def seed(session: Session) -> None:
    for i, path in enumerate(IPHONE_PATHS + UPLOAD_PATHS):
        session.add(
            MyDiaryImage(
                hash=f"h{i}",
                name=f"photo {i}",
                nextcloud_path=path,
                thumbnail_size=100,
                joplin_resource_id=f"r{i}",
                created_at=datetime(2001, 2, 3, 4, 5, 6),
            )
        )
    session.commit()


@pytest.fixture
def session(db_session: Session) -> Session:
    seed(db_session)
    return db_session


@pytest.fixture
def immich() -> FakeImmich:
    immich = FakeImmich()
    for path in IPHONE_PATHS:
        archive_asset(immich, path)
    # an unrelated image in the library, which no row names
    immich.add(original_path="/data/upload/x/IMG_0009.HEIC", original_filename="IMG_0009.HEIC")
    return immich


@pytest.fixture
def originals() -> FakeOriginals:
    return FakeOriginals(
        {
            path: generated_image(size=(30 + i, 20))
            for i, path in enumerate(UPLOAD_PATHS)
        }
    )


def rows(session: Session) -> Dict[str, tuple]:
    session.expire_all()
    return {
        r.nextcloud_path: (r.immich_asset_id, r.kind)
        for r in session.exec(select(MyDiaryImage)).all()
    }


def asset_id_at(immich: FakeImmich, nextcloud_path: str) -> str:
    path = container_path(nextcloud_path)
    return next(a.id for a in immich.assets.values() if a.original_path == path)


class TestDryRun:
    def test_reports_every_row_matched_and_writes_nothing(self, session, immich, originals):
        report = remap(session, immich, originals, dry_run=True)

        assert report.ok
        assert sorted(m.nextcloud_path for m in report.iphone) == sorted(IPHONE_PATHS)
        assert sorted(m.nextcloud_path for m in report.uploads) == sorted(UPLOAD_PATHS)
        assert report.unmatched == []
        assert set(rows(session).values()) == {(None, None)}
        assert immich.uploads == [] and immich.albums == {}

    def test_reports_an_iphone_row_with_no_asset(self, session, immich, originals):
        del immich.assets[asset_id_at(immich, IPHONE_PATHS[1])]

        report = remap(session, immich, originals, dry_run=True)

        assert not report.ok
        assert [u.nextcloud_path for u in report.unmatched] == [IPHONE_PATHS[1]]

    def test_reports_an_upload_whose_original_is_missing(self, session, immich, originals):
        del originals.files[UPLOAD_PATHS[0]]

        report = remap(session, immich, originals, dry_run=True)

        assert [u.nextcloud_path for u in report.unmatched] == [UPLOAD_PATHS[0]]

    def test_reports_a_row_outside_both_folders(self, session, immich, originals):
        session.add(
            MyDiaryImage(hash="x", thumbnail_size=1, created_at=datetime(2001, 1, 1), nextcloud_path=None)
        )
        session.commit()

        report = remap(session, immich, originals, dry_run=True)

        assert [u.nextcloud_path for u in report.unmatched] == [None]

    def test_exits_non_zero_when_anything_is_unmatched(self, session, immich, originals):
        del immich.assets[asset_id_at(immich, IPHONE_PATHS[0])]
        out = io.StringIO()

        assert run(session, immich, originals, dry_run=True, out=out) != 0
        assert IPHONE_PATHS[0] in out.getvalue()

    def test_exits_zero_when_everything_matches(self, session, immich, originals):
        assert run(session, immich, originals, dry_run=True, out=io.StringIO()) == 0


class TestRealRun:
    def test_sets_asset_id_and_kind_on_every_row(self, session, immich, originals):
        report = remap(session, immich, originals, dry_run=False)

        assert report.ok
        after = rows(session)
        for path in IPHONE_PATHS:
            assert after[path] == (asset_id_at(immich, path), PhotoKind.IPHONE)
        upload_ids = [after[path][0] for path in UPLOAD_PATHS]
        assert all(after[path][1] is PhotoKind.UPLOAD for path in UPLOAD_PATHS)
        assert sorted(upload_ids) == sorted(immich.uploads)
        assert sorted(immich.albums[UPLOADS_ALBUM]) == sorted(upload_ids)
        assert [immich.originals[after[p][0]] for p in UPLOAD_PATHS] == [
            originals.files[p] for p in UPLOAD_PATHS
        ]

    def test_running_it_again_changes_nothing(self, session, immich, originals):
        remap(session, immich, originals, dry_run=False)
        before, uploads, lists = rows(session), list(immich.uploads), immich.list_calls

        report = remap(session, immich, originals, dry_run=False)

        assert report.ok and report.iphone == [] and report.uploads == []
        assert rows(session) == before
        assert immich.uploads == uploads
        assert immich.list_calls == lists  # nothing left to look up
        assert not report.written

    def test_stops_without_writing_or_uploading_if_any_row_is_unmatched(
        self, session, immich, originals
    ):
        del immich.assets[asset_id_at(immich, IPHONE_PATHS[2])]

        report = remap(session, immich, originals, dry_run=False)

        assert not report.ok
        assert set(rows(session).values()) == {(None, None)}
        assert immich.uploads == []

    def test_an_asset_already_given_to_another_row_is_unmatched(self, session, immich, originals):
        # an Upload whose bytes Immich already holds as an archive photo
        taken = asset_id_at(immich, IPHONE_PATHS[0])
        immich.originals[taken] = originals.files[UPLOAD_PATHS[0]]

        report = remap(session, immich, originals, dry_run=False)

        assert [u.nextcloud_path for u in report.unmatched] == [UPLOAD_PATHS[0]]
        assert set(rows(session).values()) == {(None, None)}

    def test_a_read_only_key_fails_clearly(self, session, originals):
        immich = FakeImmich(read_only=True)
        for path in IPHONE_PATHS:
            archive_asset(immich, path)
        out = io.StringIO()

        assert run(session, immich, originals, dry_run=False, out=out) != 0
        assert "permission" in out.getvalue().lower()
        assert set(rows(session).values()) == {(None, None)}


class TestCaptureTimes:
    """The archive filename's time, which old rows hold, is the phone's home
    time; Immich's localDateTime is where the photo was taken."""

    @pytest.fixture
    def remapped(self, session, immich, originals):
        assert remap(session, immich, originals, dry_run=False).written
        # taken abroad, six hours ahead of the filename's time
        for n, path in enumerate(IPHONE_PATHS):
            asset_id = asset_id_at(immich, path)
            immich.assets[asset_id] = replace(
                immich.assets[asset_id], local_capture_time=datetime(2001, 2, 3, 10 + n, 5, 6)
            )
        return session

    def capture_times(self, session) -> Dict[str, datetime]:
        session.expire_all()
        return {r.nextcloud_path: r.created_at for r in session.exec(select(MyDiaryImage)).all()}

    def test_iphone_rows_take_immich_s_local_capture_time(self, remapped, immich):
        report = refresh_capture_times(remapped, immich, dry_run=False)

        assert report.changed == len(IPHONE_PATHS) and report.missing == []
        times = self.capture_times(remapped)
        assert [times[p] for p in IPHONE_PATHS] == [
            datetime(2001, 2, 3, 10, 5, 6),
            datetime(2001, 2, 3, 11, 5, 6),
            datetime(2001, 2, 3, 12, 5, 6),
        ]
        # an Upload has no Capture Time; its row keeps when it was stored
        assert {times[p] for p in UPLOAD_PATHS} == {datetime(2001, 2, 3, 4, 5, 6)}
        assert refresh_capture_times(remapped, immich, dry_run=False).changed == 0

    def test_a_dry_run_counts_and_writes_nothing(self, remapped, immich):
        assert refresh_capture_times(remapped, immich, dry_run=True).changed == len(IPHONE_PATHS)
        assert set(self.capture_times(remapped).values()) == {datetime(2001, 2, 3, 4, 5, 6)}

    def test_a_row_whose_asset_is_gone_is_reported_and_left_alone(self, remapped, immich):
        del immich.assets[asset_id_at(immich, IPHONE_PATHS[0])]

        report = refresh_capture_times(remapped, immich, dry_run=False)

        assert report.changed == len(IPHONE_PATHS) - 1
        assert [m.nextcloud_path for m in report.missing] == [IPHONE_PATHS[0]]
        assert self.capture_times(remapped)[IPHONE_PATHS[0]] == datetime(2001, 2, 3, 4, 5, 6)

    def test_a_move_bigger_than_a_timezone_shift_is_reported_and_left_alone(
        self, remapped, immich
    ):
        # a screenshot without an EXIF date: Immich dates the archive copy by
        # when Nextcloud wrote the file, days later
        asset_id = asset_id_at(immich, IPHONE_PATHS[0])
        immich.assets[asset_id] = replace(
            immich.assets[asset_id], local_capture_time=datetime(2001, 2, 13, 4, 5, 6)
        )

        report = refresh_capture_times(remapped, immich, dry_run=False)

        assert report.changed == len(IPHONE_PATHS) - 1
        assert [m.nextcloud_path for m in report.too_far] == [IPHONE_PATHS[0]]
        assert self.capture_times(remapped)[IPHONE_PATHS[0]] == datetime(2001, 2, 3, 4, 5, 6)

    def test_run_lists_the_moves_it_left_alone(self, remapped, immich, originals):
        asset_id = asset_id_at(immich, IPHONE_PATHS[0])
        immich.assets[asset_id] = replace(
            immich.assets[asset_id], local_capture_time=datetime(2001, 2, 13, 4, 5, 6)
        )
        out = io.StringIO()
        assert run(remapped, immich, originals, dry_run=True, out=out) == 0
        assert "more than a timezone shift away (left as they are): 1" in out.getvalue()
        assert IPHONE_PATHS[0] in out.getvalue()

    def test_run_refreshes_them_after_the_remap(self, remapped, immich, originals):
        out = io.StringIO()
        assert run(remapped, immich, originals, dry_run=False, out=out) == 0
        assert "Capture Times updated: 3" in out.getvalue()
        assert self.capture_times(remapped)[IPHONE_PATHS[0]] == datetime(2001, 2, 3, 10, 5, 6)
