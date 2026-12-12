# -*- coding: utf-8 -*-
"""The side-by-side phone run's check: did the Immich app back up every photo
the Nextcloud app did?"""

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from mydiary.phone_backup_check import capture_window, compare

from tests.fake_immich import FakeImmich

LIBRARY_ID = "11b00000-0000-4000-8000-000000000002"
DAY = date(2001, 2, 3)


def nextcloud_path(name: str) -> str:
    """A made-up archive file as the Nextcloud listing gives it."""
    return f"H1phone_sync/2001/02/{quote(name)}"


def archive_asset(immich: FakeImmich, name: str, taken: datetime):
    return immich.add(
        original_filename=name,
        original_path=f"/mnt/nextcloud-photos/2001/02/{name}",
        library_id=LIBRARY_ID,
        local_capture_time=taken,
    )


def test_a_photo_both_apps_backed_up_is_not_missing():
    immich = FakeImmich()
    taken = datetime(2001, 2, 3, 4, 5, 6, 120000)
    archive_asset(immich, "01-02-03 04-05-06 0042.jpg", taken)
    immich.add(original_filename="IMG_0042.HEIC", local_capture_time=taken)

    [report] = compare({DAY: [nextcloud_path("01-02-03 04-05-06 0042.jpg")]}, immich.list_assets())

    assert report.day == DAY
    assert report.nextcloud == 1
    assert (report.missing, report.not_indexed, report.immich_only, report.no_key) == ([], [], [], [])


def test_a_photo_only_nextcloud_backed_up_is_missing():
    immich = FakeImmich()
    archive_asset(immich, "01-02-03 04-05-06 0042.jpg", datetime(2001, 2, 3, 4, 5, 6))

    [report] = compare({DAY: [nextcloud_path("01-02-03 04-05-06 0042.jpg")]}, immich.list_assets())

    assert report.missing == ["01-02-03 04-05-06 0042.jpg"]


def test_one_upload_from_a_same_second_pair_leaves_the_other_missing():
    immich = FakeImmich()
    taken = datetime(2001, 2, 3, 4, 5, 6)
    names = ["01-02-03 04-05-06 0042.jpg", "01-02-03 04-05-06 0043.jpg"]
    for name in names:
        archive_asset(immich, name, taken)
    immich.add(original_filename="IMG_0042.HEIC", local_capture_time=taken)

    [report] = compare({DAY: [nextcloud_path(n) for n in names]}, immich.list_assets())

    assert report.missing == ["01-02-03 04-05-06 0043.jpg"]


def test_a_saved_image_without_an_exif_date_still_matches_its_upload():
    immich = FakeImmich()
    immich.add(
        original_filename="01-02-03 20-42-22 0042.jpg",
        original_path="/mnt/nextcloud-photos/2001/02/01-02-03 20-42-22 0042.jpg",
        library_id=LIBRARY_ID,
        local_capture_time=datetime(2001, 2, 4, 12, 51, 16),
        exif_make=None,
    )
    immich.add(original_filename="IMG_0042.JPG", local_capture_time=datetime(2001, 2, 4, 1, 42, 22), exif_make=None)

    reports = compare({DAY: [nextcloud_path("01-02-03 20-42-22 0042.jpg")], date(2001, 2, 4): []}, immich.list_assets())

    assert [(r.missing, r.immich_only) for r in reports] == [([], []), ([], [])]


def test_an_archive_copy_dated_by_a_late_file_write_is_matched_by_its_name():
    # no EXIF date, and Nextcloud wrote the file weeks later, so the archive
    # copy's Capture Time is past same_photo's window; its name keeps the time
    immich = FakeImmich()
    immich.add(
        original_filename="01-02-03 20-42-22 0042.jpg",
        original_path="/mnt/nextcloud-photos/2001/02/01-02-03 20-42-22 0042.jpg",
        library_id=LIBRARY_ID,
        local_capture_time=datetime(2001, 3, 30, 0, 6, 54),
        exif_make=None,
    )
    immich.add(original_filename="IMG_0042.JPG", local_capture_time=datetime(2001, 2, 4, 1, 42, 22), exif_make=None)

    reports = compare({DAY: [nextcloud_path("01-02-03 20-42-22 0042.jpg")], date(2001, 2, 4): []}, immich.list_assets())

    assert [(r.missing, r.immich_only) for r in reports] == [([], []), ([], [])]


def test_a_file_the_archive_library_has_not_indexed_is_matched_by_its_name():
    # after the move, the folder Nextcloud recreates isn't in Immich at all;
    # the name's time can be hours off, by the phone's time zone
    immich = FakeImmich()
    immich.add(original_filename="IMG_0042.HEIC", local_capture_time=datetime(2001, 2, 3, 9, 5, 6))
    names = ["01-02-03 04-05-06 0042.jpg", "01-02-03 04-05-07 0043.jpg"]

    [report] = compare({DAY: [nextcloud_path(n) for n in names]}, immich.list_assets())

    assert report.not_indexed == names
    assert report.missing == ["01-02-03 04-05-07 0043.jpg"]
    assert report.immich_only == []


def test_an_upload_with_no_archive_copy_is_reported_on_its_capture_day():
    # e.g. a Live Photo whose still the Nextcloud app never uploaded
    immich = FakeImmich()
    immich.add(original_filename="IMG_0042.HEIC", local_capture_time=datetime(2001, 2, 3, 23, 59, 59))
    immich.add(original_filename="IMG_0043.HEIC", local_capture_time=datetime(2001, 2, 4, 0, 0, 1))

    reports = compare({DAY: [], date(2001, 2, 4): []}, immich.list_assets())

    assert [r.immich_only for r in reports] == [["IMG_0042.HEIC"], ["IMG_0043.HEIC"]]


def test_an_upload_with_only_a_capture_instant_is_still_reported():
    immich = FakeImmich()
    immich.add(
        original_filename="IMG_0042.HEIC",
        local_capture_time=None,
        captured_at=datetime(2001, 2, 3, 12, 0, 0, tzinfo=timezone.utc),
    )

    [report] = compare({DAY: []}, immich.list_assets())

    assert report.immich_only == ["IMG_0042.HEIC"]


def test_uploads_outside_the_range_are_left_out():
    immich = FakeImmich()
    immich.add(original_filename="IMG_0042.HEIC", local_capture_time=datetime(2001, 2, 2, 23, 0, 0))

    [report] = compare({DAY: []}, immich.list_assets())

    assert report.immich_only == []


def test_the_immich_window_covers_local_days_in_any_time_zone():
    start, end = capture_window(DAY, DAY)
    # late on DAY, local time, at both ends of the world's offsets
    for offset in (-12, 14):
        local_late = datetime(2001, 2, 3, 23, 59, 59, tzinfo=timezone(timedelta(hours=offset)))
        local_early = datetime(2001, 2, 3, 0, 0, 0, tzinfo=timezone(timedelta(hours=offset)))
        assert start <= local_early and local_late <= end


def test_a_photo_without_a_camera_counter_cannot_be_matched():
    immich = FakeImmich()
    archive_asset(immich, "01-02-03 04-05-06 zed_.jpg", datetime(2001, 2, 3, 4, 5, 6))

    [report] = compare({DAY: [nextcloud_path("01-02-03 04-05-06 zed_.jpg")]}, immich.list_assets())

    assert report.no_key == ["01-02-03 04-05-06 zed_.jpg"]
    assert report.missing == []
