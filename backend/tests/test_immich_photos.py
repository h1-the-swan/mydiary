"""Tests for the day's photos from Immich: capture window, kinds, and the photo
source (no external APIs)."""

from datetime import datetime, timezone

import pendulum
from sqlmodel import Session

from mydiary.immich_photos import ARCHIVE_CONTAINER_ROOT, ImmichPhotoSource, capture_window, classify
from mydiary.models import TimeZoneChange
from mydiary.photo_source import PhotoKind, PhotoSource
from tests.fake_immich import OWNER_ID, FakeImmich

ARCHIVE_LIBRARY = "1ib00000-0000-4000-8000-000000000001"
SOMEONE_ELSE = "0b0e0000-0000-4000-8000-000000000099"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


def test_a_day_s_window_runs_from_local_midnight_to_midnight(db_session: Session):
    db_session.add(
        TimeZoneChange(
            changed_at=pendulum.datetime(2000, 1, 1), tz_before="UTC", tz_after="America/New_York"
        )
    )
    db_session.commit()
    # made-up dates throughout; New York is UTC-5 in February
    start, end = capture_window("2001-02-03", db_session)
    assert start == utc(2001, 2, 3, 5)
    assert end == utc(2001, 2, 4, 4, 59, 59, 999999)


def test_on_the_day_of_a_timezone_change_the_window_is_in_the_new_timezone(
    db_session: Session,
):
    db_session.add(
        TimeZoneChange(
            changed_at=pendulum.datetime(2000, 1, 1), tz_before="UTC", tz_after="America/New_York"
        )
    )
    db_session.add(
        TimeZoneChange(
            changed_at=pendulum.datetime(2001, 2, 3, 15),
            tz_before="America/New_York",
            tz_after="America/Los_Angeles",
        )
    )
    db_session.commit()
    start, end = capture_window("2001-02-03", db_session)
    assert start == utc(2001, 2, 3, 8)
    assert end == utc(2001, 2, 4, 7, 59, 59, 999999)
    # the day before is still in the earlier timezone
    assert capture_window("2001-02-02", db_session)[0] == utc(2001, 2, 2, 5)


def test_it_is_a_photo_source():
    assert isinstance(ImmichPhotoSource(FakeImmich(), set()), PhotoSource)


def test_an_iphone_photo_is_named_and_timed_from_its_asset():
    immich = FakeImmich()
    asset = immich.add(
        original_filename="IMG_0042.HEIC",
        local_capture_time=datetime(2024, 5, 18, 9, 30, 5),
        captured_at=utc(2024, 5, 18, 13, 30, 5),
    )
    photo = ImmichPhotoSource(immich, set()).resolve(asset.id)
    assert photo.id == asset.id
    assert photo.kind is PhotoKind.IPHONE
    assert photo.name == "IMG_0042"
    # Capture Time is local wall-clock time, naive
    assert photo.capture_time == datetime(2024, 5, 18, 9, 30, 5)


def test_an_archive_file_is_an_iphone_photo_even_without_iphone_exif():
    immich = FakeImmich()
    asset = immich.add(
        original_filename="24-05-18 09-30-05 0042.jpg",
        original_path=f"{ARCHIVE_CONTAINER_ROOT}/2024/05/24-05-18 09-30-05 0042.jpg",
        library_id=ARCHIVE_LIBRARY,
        exif_make=None,
        exif_model=None,
    )
    assert ImmichPhotoSource(immich, set()).resolve(asset.id).kind is PhotoKind.IPHONE


def test_any_other_image_is_a_library_photo():
    immich = FakeImmich()
    asset = immich.add(original_filename="scan.png", exif_make="Canon", exif_model="EOS")
    assert ImmichPhotoSource(immich, set()).resolve(asset.id).kind is PhotoKind.LIBRARY


def test_an_upload_is_known_by_its_id_and_has_no_capture_time():
    immich = FakeImmich()
    asset = immich.add(
        original_filename="beach day.jpg", local_capture_time=datetime(2024, 5, 18, 9)
    )
    photo = ImmichPhotoSource(immich, {asset.id}).resolve(asset.id)
    assert photo.kind is PhotoKind.UPLOAD
    assert photo.capture_time is None


def test_the_bytes_to_shrink_are_the_preview_fetched_only_when_asked_for():
    immich = FakeImmich()
    asset = immich.add()
    fetched = []
    real_preview = immich.preview
    immich.preview = lambda asset_id: fetched.append(asset_id) or real_preview(asset_id)
    photo = ImmichPhotoSource(immich, set()).resolve(asset.id)
    assert fetched == []
    assert photo.fetch() == real_preview(asset.id)
    assert fetched == [asset.id]


class TestClassify:
    def archive_file(self, immich, **kwargs):
        return immich.add(
            original_filename="01-02-03 04-05-06 0042.jpg",
            original_path=f"{ARCHIVE_CONTAINER_ROOT}/2001/02/01-02-03 04-05-06 0042.jpg",
            library_id=ARCHIVE_LIBRARY,
            **kwargs,
        )

    def test_each_kind(self):
        immich = FakeImmich()
        phone = immich.add(original_filename="IMG_0042.HEIC")
        upload = immich.add(original_filename="beach day.jpg")
        other = immich.add(original_filename="DSC_0001.JPG", exif_make="Canon", exif_model="EOS")
        assert [classify(a, {upload.id}, OWNER_ID) for a in (phone, upload, other)] == [
            PhotoKind.IPHONE,
            PhotoKind.UPLOAD,
            PhotoKind.LIBRARY,
        ]

    def test_without_an_exif_make_a_phone_named_file_is_an_iphone_photo(self):
        # iPhone screenshots and saved images have no make, but keep the
        # camera roll's IMG_NNNN name; archive files count whatever their name
        immich = FakeImmich()
        screenshot = immich.add(original_filename="IMG_0043.PNG", exif_make=None, exif_model=None)
        saved = immich.add(original_filename="IMG_0044.JPEG", exif_make=None, exif_model=None)
        archived = self.archive_file(immich, exif_make=None, exif_model=None)
        other_name = immich.add(original_filename="download.png", exif_make=None, exif_model=None)
        assert [classify(a, set(), OWNER_ID) for a in (screenshot, saved, archived, other_name)] == [
            PhotoKind.IPHONE,
            PhotoKind.IPHONE,
            PhotoKind.IPHONE,
            PhotoKind.LIBRARY,
        ]

    def test_a_camera_that_also_names_files_img_nnnn_is_a_library_photo(self):
        immich = FakeImmich()
        camera = immich.add(original_filename="IMG_0045.JPG", exif_make="Canon", exif_model="EOS")
        assert classify(camera, set(), OWNER_ID) is PhotoKind.LIBRARY

    def test_an_iphone_photo_owned_by_someone_else_is_a_library_photo(self):
        immich = FakeImmich()
        theirs = immich.add(original_filename="IMG_0042.HEIC", owner_id=SOMEONE_ELSE)
        assert classify(theirs, set(), OWNER_ID) is PhotoKind.LIBRARY
        # without a known owner, nothing is ruled out by owner
        assert classify(theirs, set(), None) is PhotoKind.IPHONE

    def test_an_airdropped_iphone_photo_counts_as_an_iphone_photo(self):
        # any iPhone counts: mydiary can't tell
        # the diarist's iPhone from another one, so a photo AirDropped into
        # the diarist's library from another iPhone is an iPhone Photo
        immich = FakeImmich()
        airdropped = immich.add(original_filename="IMG_0042.HEIC", exif_model="iPhone 17")
        assert classify(airdropped, set(), OWNER_ID) is PhotoKind.IPHONE
