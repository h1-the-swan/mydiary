"""Tests for the Nextcloud-backed photo source (no external APIs)."""

import pendulum

from mydiary.nextcloud_connector import MyDiaryNextcloud, NextcloudPhotoSource
from mydiary.photo_source import PhotoKind, PhotoSource


class OfflineNextcloud(MyDiaryNextcloud):
    def __init__(self):
        super().__init__(url="http://nextcloud.invalid")
        self.fetched = []

    def get_image(self, path_to_file: str) -> bytes:
        self.fetched.append(path_to_file)
        return b"bytes of " + path_to_file.encode()


def test_it_is_a_photo_source():
    assert isinstance(NextcloudPhotoSource(OfflineNextcloud()), PhotoSource)


def test_an_iphone_photo_takes_name_and_capture_time_from_its_filename():
    photo = NextcloudPhotoSource(OfflineNextcloud()).resolve(
        "H1phone_sync/2024/05/24-05-18%2013-50-28%209143.jpg"
    )
    assert photo.id == "H1phone_sync/2024/05/24-05-18%2013-50-28%209143.jpg"
    assert photo.kind is PhotoKind.IPHONE
    assert photo.name == "24-05-18 13-50-28 9143"
    assert photo.capture_time == pendulum.datetime(
        2024, 5, 18, 13, 50, 28, 914300, tz="local"
    )


def test_an_upload_is_told_apart_by_its_folder():
    photo = NextcloudPhotoSource(OfflineNextcloud()).resolve(
        "mydiary_uploads/2024/05/some%20upload.jpg"
    )
    assert photo.kind is PhotoKind.UPLOAD
    assert photo.name == "some upload"
    assert photo.capture_time is None


def test_an_upload_has_no_capture_time_even_with_an_iphone_style_name():
    photo = NextcloudPhotoSource(OfflineNextcloud()).resolve(
        "mydiary_uploads/2024/05/24-05-18%2013-50-28%209143.jpg"
    )
    assert photo.kind is PhotoKind.UPLOAD
    assert photo.capture_time is None


def test_bytes_are_fetched_only_when_asked_for():
    nextcloud = OfflineNextcloud()
    path = "H1phone_sync/2024/05/24-05-18%2013-50-28%209143.jpg"
    photo = NextcloudPhotoSource(nextcloud).resolve(path)
    assert nextcloud.fetched == []
    assert photo.fetch() == b"bytes of " + path.encode()
    assert nextcloud.fetched == [path]
