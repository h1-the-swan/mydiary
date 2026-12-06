# -*- coding: utf-8 -*-
"""The dedupe key: when two Immich assets are the same photo."""

from datetime import datetime, timedelta, timezone

from mydiary.photo_dedupe import dedupe, dedupe_key, img_number, same_photo

from tests.fake_immich import FakeImmich

LIBRARY_ID = "11b00000-0000-4000-8000-000000000002"
TAKEN = datetime(2001, 2, 3, 4, 5, 6)


def test_archive_copy_and_phone_upload_share_a_key():
    immich = FakeImmich()
    archive = immich.add(
        original_filename="01-02-03 04-05-06 0042.jpg",
        library_id=LIBRARY_ID,
        local_capture_time=TAKEN.replace(microsecond=120000),
    )
    upload = immich.add(original_filename="IMG_0042.HEIC", local_capture_time=TAKEN.replace(microsecond=120000))

    assert dedupe_key(archive) == dedupe_key(upload) == (TAKEN, "0042")


def test_a_burst_in_one_second_keeps_its_photos_apart():
    immich = FakeImmich()
    first = immich.add(original_filename="IMG_0042.HEIC", local_capture_time=TAKEN)
    second = immich.add(original_filename="IMG_0043.HEIC", local_capture_time=TAKEN)

    assert dedupe_key(first) != dedupe_key(second)


def test_the_counter_alone_is_not_the_key():
    immich = FakeImmich()
    this_year = immich.add(original_filename="IMG_0042.HEIC", local_capture_time=TAKEN)
    after_wrapping = immich.add(original_filename="IMG_0042.HEIC", local_capture_time=TAKEN.replace(year=2005))

    assert dedupe_key(this_year) != dedupe_key(after_wrapping)


def test_an_asset_without_a_counter_or_a_capture_time_has_no_key():
    immich = FakeImmich()
    saved = immich.add(original_filename="01-02-03 04-05-06 zed_.jpg", local_capture_time=TAKEN)
    batch = immich.add(original_filename="01-02-03 04-05-06 45.jpg", local_capture_time=TAKEN)
    undated = immich.add(original_filename="IMG_0042.PNG", local_capture_time=None)

    assert [dedupe_key(a) for a in (saved, batch, undated)] == [None, None, None]


def test_a_photo_without_an_exif_date_matches_by_counter_and_nearby_instant():
    # the archive copy's time is when Nextcloud wrote the file; the upload's is
    # the phone's creation time, read as UTC
    immich = FakeImmich()
    archive = immich.add(
        original_filename="01-02-03 20-42-22 0042.jpg",
        library_id=LIBRARY_ID,
        captured_at=datetime(2001, 2, 4, 12, 51, 16, tzinfo=timezone.utc),
        local_capture_time=datetime(2001, 2, 4, 12, 51, 16),
        exif_make=None,
    )
    upload = immich.add(
        original_filename="IMG_0042.JPG",
        captured_at=datetime(2001, 2, 4, 1, 42, 22, tzinfo=timezone.utc),
        local_capture_time=datetime(2001, 2, 4, 1, 42, 22),
        exif_make=None,
    )

    assert dedupe_key(archive) != dedupe_key(upload)
    assert same_photo(archive, upload)


def test_the_loose_match_needs_the_counter_and_a_nearby_instant():
    immich = FakeImmich()
    taken = datetime(2001, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
    photo = immich.add(original_filename="IMG_0042.JPG", captured_at=taken)
    other_counter = immich.add(original_filename="IMG_0043.JPG", captured_at=taken)
    after_wrapping = immich.add(original_filename="IMG_0042.JPG", captured_at=taken + timedelta(days=400))
    undated = immich.add(original_filename="IMG_0042.JPG", captured_at=None)

    assert not same_photo(photo, other_counter)
    assert not same_photo(photo, after_wrapping)
    assert not same_photo(photo, undated)


def test_img_number_reads_both_name_forms():
    assert img_number("01-02-03 04-05-06 0007.jpg") == "0007"
    assert img_number("img_0007.heic") == "0007"
    # iOS's name for an edited photo
    assert img_number("IMG_E0007.HEIC") == "0007"
    assert img_number("holiday.jpg") is None


class TestDedupe:
    """One asset per photo: the one a note references, otherwise the one in
    the phone's upload library (the Immich app's)."""

    def pair(self, immich):
        archive = immich.add(
            original_filename="01-02-03 04-05-06 0042.jpg",
            library_id=LIBRARY_ID,
            local_capture_time=TAKEN,
            captured_at=TAKEN.replace(tzinfo=timezone.utc),
        )
        phone = immich.add(
            original_filename="IMG_0042.HEIC",
            local_capture_time=TAKEN.replace(microsecond=250000),
            captured_at=TAKEN.replace(microsecond=250000, tzinfo=timezone.utc),
        )
        return archive, phone

    def test_with_neither_in_a_note_the_phone_upload_wins(self):
        immich = FakeImmich()
        archive, phone = self.pair(immich)
        assert dedupe([archive, phone], in_note=set()) == [phone]
        assert dedupe([phone, archive], in_note=set()) == [phone]

    def test_the_one_a_note_references_wins(self):
        immich = FakeImmich()
        archive, phone = self.pair(immich)
        assert dedupe([phone, archive], in_note={archive.id}) == [archive]

    def test_two_phone_uploads_with_one_number_stay_apart(self):
        # e.g. an AirDropped photo whose number another iPhone gave it: only
        # an archive copy and a phone upload are taken for one photo
        immich = FakeImmich()
        mine = immich.add(original_filename="IMG_0042.HEIC", captured_at=TAKEN.replace(tzinfo=timezone.utc))
        theirs = immich.add(
            original_filename="IMG_0042.HEIC",
            captured_at=TAKEN.replace(hour=9, tzinfo=timezone.utc),
            exif_model="iPhone 17",
        )
        assert dedupe([mine, theirs], in_note=set()) == [mine, theirs]

    def test_photos_in_the_same_second_with_different_numbers_stay_apart(self):
        immich = FakeImmich()
        first = immich.add(original_filename="IMG_0042.HEIC", local_capture_time=TAKEN)
        second = immich.add(original_filename="IMG_0043.HEIC", local_capture_time=TAKEN)
        unnumbered = immich.add(original_filename="saved.png", local_capture_time=TAKEN)
        also_unnumbered = immich.add(original_filename="saved.png", local_capture_time=TAKEN)
        assert dedupe([first, second, unnumbered, also_unnumbered], in_note=set()) == [
            first,
            second,
            unnumbered,
            also_unnumbered,
        ]
