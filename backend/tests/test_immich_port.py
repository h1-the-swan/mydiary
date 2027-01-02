# -*- coding: utf-8 -*-
"""Contract tests for `HttpImmich`.

By default they run against `MockImmichServer`, an `httpx.MockTransport`
handler that answers with Immich v3 response shapes. To check an Immich
upgrade, run them against the real server instead:

    IMMICH_LIVE=readonly IMMICH_URL=... IMMICH_API_KEY=... pytest -m external_api tests/test_immich_port.py

`IMMICH_LIVE=readonly` expects a key without upload or album permissions and
checks that writes are refused. `IMMICH_LIVE=readwrite` expects the primary
key and really uploads a generated image and adds it to an album named by
`IMMICH_LIVE_ALBUM` (default "mydiary contract test"); clean up in Immich
afterwards. Live reads use the capture window of the UTC day in
`IMMICH_LIVE_DAY` (YYYY-MM-DD), defaulting to the 30 days before now.
"""

import io
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import httpx
import pytest
from PIL import Image

from mydiary.immich_port import (
    AssetNotFound,
    HttpImmich,
    ImmichPort,
    MediaNotReady,
    PermissionDenied,
    PhotoAsset,
)

LIVE = os.environ.get("IMMICH_LIVE", "")
OWNER_ID = "0b0e0000-0000-4000-8000-000000000001"
LIBRARY_ID = "11b00000-0000-4000-8000-000000000002"


def image_bytes(fmt: str = "JPEG", size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (120, 160, 200)).save(buf, format=fmt)
    return buf.getvalue()


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def asset_response(
    *,
    id: str,
    taken: datetime,
    utc_offset_hours: int = -4,
    filename: str = "IMG_0001.HEIC",
    path: str = "/data/upload/x/IMG_0001.HEIC",
    library_id: Optional[str] = None,
    type: str = "IMAGE",
    visibility: str = "timeline",
    make: Optional[str] = "Apple",
    model: Optional[str] = "iPhone 16",
) -> dict:
    """An asset as Immich v3 returns it from search and from GET /assets/{id}."""
    local = (taken + timedelta(hours=utc_offset_hours)).replace(tzinfo=timezone.utc)
    return {
        "id": id,
        "type": type,
        "visibility": visibility,
        "ownerId": OWNER_ID,
        "libraryId": library_id,
        "originalPath": path,
        "originalFileName": filename,
        "originalMimeType": "image/heic" if filename.lower().endswith("heic") else "image/jpeg",
        "fileCreatedAt": iso(taken),
        "fileModifiedAt": iso(taken),
        "localDateTime": iso(local),
        "createdAt": iso(taken),
        "updatedAt": iso(taken),
        "isFavorite": False,
        "isArchived": False,
        "isTrashed": False,
        "isOffline": False,
        "isEdited": False,
        "hasMetadata": True,
        "checksum": "c2hhMQ==",
        "duplicateId": None,
        "livePhotoVideoId": None,
        "duration": "0:00:00.00000",
        "thumbhash": None,
        "resized": True,
        "width": 4032,
        "height": 3024,
        "people": [],
        "exifInfo": {
            "make": make,
            "model": model,
            "timeZone": f"UTC{utc_offset_hours:+d}",
            "dateTimeOriginal": iso(taken),
            # anonymized constants (docs/privacy-location-data.md): PhotoAsset must drop them
            "latitude": 33.5,
            "longitude": -42.0,
            "city": "Nowhere",
            "state": "Nowhere",
            "country": "Nowhere",
        },
    }


class MockImmichServer:
    """Answers the Immich v3 endpoints `HttpImmich` uses, from memory."""

    def __init__(self, permissions: Optional[set] = None) -> None:
        self.assets: Dict[str, dict] = {}
        self.media: Dict[str, bytes] = {}  # asset id -> original bytes
        self.no_previews: set = set()  # asset ids whose previews aren't generated yet
        self.albums: List[dict] = []
        self.requests: List[httpx.Request] = []
        self.permissions = permissions  # None means every permission

    def add(self, **kwargs) -> dict:
        asset = asset_response(**kwargs)
        self.assets[asset["id"]] = asset
        return asset

    def _denied(self, permission: str) -> Optional[httpx.Response]:
        if self.permissions is not None and permission not in self.permissions:
            return httpx.Response(403, json={"message": f"Missing required permission: {permission}"})
        return None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("x-api-key") != "test-key":
            return httpx.Response(401, json={"message": "Invalid API key"})
        path = request.url.path.removeprefix("/api")
        parts = path.strip("/").split("/")
        method = request.method
        if method == "POST" and path == "/search/metadata":
            return self._search(request)
        if method == "GET" and len(parts) == 2 and parts[0] == "assets":
            return self._get_asset(parts[1])
        if method == "GET" and len(parts) == 3 and parts[0] == "assets" and parts[2] == "thumbnail":
            return self._thumbnail(parts[1], request.url.params.get("size", "thumbnail"))
        if method == "POST" and path == "/assets":
            return self._denied("asset.upload") or self._upload(request)
        if method == "GET" and path == "/albums":
            return self._denied("album.read") or httpx.Response(200, json=self.albums)
        if method == "POST" and path == "/albums":
            return self._denied("album.create") or self._create_album(json.loads(request.content))
        if method == "PUT" and len(parts) == 3 and parts[0] == "albums" and parts[2] == "assets":
            return self._denied("albumAsset.create") or self._add_to_album(
                parts[1], json.loads(request.content)["ids"]
            )
        return httpx.Response(404, json={"message": "Not Found"})

    def _get_asset(self, asset_id: str) -> httpx.Response:
        if asset_id not in self.assets:
            return httpx.Response(400, json={"message": "Not found or no asset.read access"})
        return httpx.Response(200, json={**self.assets[asset_id], "owner": {}, "tags": [], "stack": None})

    def _thumbnail(self, asset_id: str, size: str) -> httpx.Response:
        if asset_id not in self.assets:
            return httpx.Response(400, json={"message": "Not found or no asset.view access"})
        if asset_id in self.no_previews:
            return httpx.Response(404, json={"message": "Asset media not found"})
        if size == "preview":
            return httpx.Response(200, content=image_bytes("JPEG"), headers={"content-type": "image/jpeg"})
        return httpx.Response(200, content=image_bytes("WEBP"), headers={"content-type": "image/webp"})

    def _upload(self, request: httpx.Request) -> httpx.Response:
        content = request.read()
        # pick the file out of the multipart body well enough for a mock
        boundary = request.headers["content-type"].split("boundary=")[1].encode()
        fields = {}
        for part in content.split(b"--" + boundary):
            head, _, data = part.partition(b"\r\n\r\n")
            if b'name="' not in head:
                continue
            name = head.split(b'name="')[1].split(b'"')[0].decode()
            fields[name] = (head, data.removesuffix(b"\r\n"))
        assert "fileCreatedAt" in fields and "fileModifiedAt" in fields
        head, data = fields["assetData"]
        filename = head.split(b'filename="')[1].split(b'"')[0].decode()
        for asset_id, existing in self.media.items():
            if existing == data:
                return httpx.Response(200, json={"id": asset_id, "status": "duplicate"})
        asset_id = str(uuid.uuid4())
        # with no EXIF date, Immich takes the capture time from fileCreatedAt
        created = fields["fileCreatedAt"][1].decode()
        self.add(
            id=asset_id,
            taken=datetime.fromisoformat(created.replace("Z", "+00:00")),
            filename=filename,
            path=f"/data/upload/{OWNER_ID}/{filename}",
            make=None,
            model=None,
        )
        self.media[asset_id] = data
        return httpx.Response(201, json={"id": asset_id, "status": "created"})

    def _create_album(self, body: dict) -> httpx.Response:
        album = {
            "id": str(uuid.uuid4()),
            "albumName": body["albumName"],
            "ownerId": OWNER_ID,
            "assetCount": 0,
            "assetIds": [],
            "shared": False,
        }
        self.albums.append(album)
        self._add_to_album(album["id"], body.get("assetIds", []))
        return httpx.Response(201, json={k: v for k, v in album.items() if k != "assetIds"})

    def _add_to_album(self, album_id: str, ids: List[str]) -> httpx.Response:
        album = next(a for a in self.albums if a["id"] == album_id)
        results = []
        for asset_id in ids:
            if asset_id in album["assetIds"]:
                results.append({"id": asset_id, "success": False, "error": "duplicate"})
            else:
                album["assetIds"].append(asset_id)
                results.append({"id": asset_id, "success": True})
        album["assetCount"] = len(album["assetIds"])
        return httpx.Response(200, json=results)

    def _search(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        matches = [
            a
            for a in self.assets.values()
            if (body.get("type") is None or a["type"] == body["type"])
            and (body.get("visibility") is None or a["visibility"] == body["visibility"])
            and ("takenAfter" not in body or a["fileCreatedAt"] >= body["takenAfter"])
            and ("takenBefore" not in body or a["fileCreatedAt"] <= body["takenBefore"])
        ]
        # Immich orders a metadata search newest first
        matches.sort(key=lambda a: a["fileCreatedAt"], reverse=True)
        size = body.get("size", 250)
        page = int(body.get("page", 1))
        items = matches[(page - 1) * size : page * size]
        more = page * size < len(matches)
        return httpx.Response(
            200,
            json={
                "albums": {"total": 0, "count": 0, "items": [], "facets": []},
                "assets": {
                    "total": len(items),
                    "count": len(items),
                    "items": items,
                    "facets": [],
                    "nextPage": str(page + 1) if more else None,
                    "nextCursor": None,
                },
            },
        )


DAY_START = datetime(2001, 2, 3, 5, 0, tzinfo=timezone.utc)
DAY_END = DAY_START + timedelta(days=1)


@pytest.fixture
def server() -> MockImmichServer:
    return MockImmichServer()


@pytest.fixture
def immich(server: MockImmichServer) -> HttpImmich:
    if LIVE:
        pytest.skip("mock-server test")
    return HttpImmich(
        "http://immich.invalid", "test-key", transport=httpx.MockTransport(server), page_size=2
    )


def test_it_is_an_immich_port(immich):
    assert isinstance(immich, ImmichPort)


class TestTheKeysOwner:
    def test_is_the_owner_of_the_assets_a_search_finds(self, server, immich):
        server.add(id=str(uuid.UUID(int=1)), taken=DAY_START)
        server.add(id=str(uuid.UUID(int=2)), taken=DAY_START)
        assert immich.owner_id() == OWNER_ID
        # asked once, then remembered
        assert immich.owner_id() == OWNER_ID
        assert len(server.requests) == 1

    def test_is_unknown_while_the_library_is_empty(self, immich):
        assert immich.owner_id() is None


class TestListingACaptureWindow:
    def test_pages_until_it_runs_out_and_keeps_only_timeline_images(self, server, immich):
        inside = [
            server.add(id=str(uuid.UUID(int=i)), taken=DAY_START + timedelta(hours=i))
            for i in range(1, 6)
        ]
        server.add(id=str(uuid.UUID(int=10)), taken=DAY_START - timedelta(minutes=1))
        server.add(id=str(uuid.UUID(int=11)), taken=DAY_END + timedelta(minutes=1))
        server.add(id=str(uuid.UUID(int=12)), taken=DAY_START + timedelta(hours=2), type="VIDEO")
        server.add(
            id=str(uuid.UUID(int=13)), taken=DAY_START + timedelta(hours=2), visibility="hidden"
        )

        assets = immich.list_assets(DAY_START, DAY_END)

        assert sorted(a.id for a in assets) == sorted(a["id"] for a in inside)
        assert len(server.requests) == 3  # 5 assets at 2 a page

    def test_an_asset_carries_its_capture_times_and_no_location(self, server, immich):
        taken = DAY_START + timedelta(hours=3, minutes=7, seconds=9, milliseconds=250)
        server.add(
            id=str(uuid.UUID(int=1)),
            taken=taken,
            utc_offset_hours=-4,
            filename="01-02-03 04-07-09 0042.jpg",
            path="/mnt/archive/2001/02/01-02-03 04-07-09 0042.jpg",
            library_id=LIBRARY_ID,
        )

        (asset,) = immich.list_assets(DAY_START, DAY_END)

        assert asset == PhotoAsset(
            id=str(uuid.UUID(int=1)),
            local_capture_time=datetime(2001, 2, 3, 4, 7, 9, 250000),
            captured_at=taken,
            original_filename="01-02-03 04-07-09 0042.jpg",
            original_path="/mnt/archive/2001/02/01-02-03 04-07-09 0042.jpg",
            mime_type="image/jpeg",
            is_favorite=False,
            library_id=LIBRARY_ID,
            owner_id=OWNER_ID,
            exif_make="Apple",
            exif_model="iPhone 16",
        )
        assert asset.local_capture_time.tzinfo is None
        assert not any("lat" in f or "lon" in f or "city" in f for f in vars(asset))


class TestOneAsset:
    def test_gets_an_asset_by_id(self, server, immich):
        server.add(id=str(uuid.UUID(int=1)), taken=DAY_START, filename="IMG_0042.HEIC")

        asset = immich.get_asset(str(uuid.UUID(int=1)))

        assert asset.id == str(uuid.UUID(int=1))
        assert asset.original_filename == "IMG_0042.HEIC"

    def test_an_unknown_id_is_not_found(self, immich):
        with pytest.raises(AssetNotFound):
            immich.get_asset(str(uuid.UUID(int=99)))


class TestRenditions:
    def test_thumbnail_is_a_small_image(self, server, immich):
        server.add(id=str(uuid.UUID(int=1)), taken=DAY_START)

        data = immich.thumbnail(str(uuid.UUID(int=1)))

        assert Image.open(io.BytesIO(data)).format == "WEBP"

    def test_preview_is_a_jpeg(self, server, immich):
        server.add(id=str(uuid.UUID(int=1)), taken=DAY_START)

        data = immich.preview(str(uuid.UUID(int=1)))

        assert Image.open(io.BytesIO(data)).format == "JPEG"

    def test_a_rendition_not_generated_yet_is_not_ready(self, server, immich):
        server.add(id=str(uuid.UUID(int=1)), taken=DAY_START)
        server.no_previews.add(str(uuid.UUID(int=1)))

        with pytest.raises(MediaNotReady):
            immich.preview(str(uuid.UUID(int=1)))
        with pytest.raises(MediaNotReady):
            immich.thumbnail(str(uuid.UUID(int=1)))

    def test_a_rendition_of_an_unknown_id_is_not_found(self, immich):
        with pytest.raises(AssetNotFound):
            immich.preview(str(uuid.UUID(int=99)))


class TestUploads:
    def test_an_upload_returns_its_asset(self, immich):
        asset = immich.upload(image_bytes(), "some upload.jpg")

        assert asset.original_filename == "some upload.jpg"
        assert immich.get_asset(asset.id) == asset

    def test_an_upload_carries_the_file_s_time(self, immich):
        # made-up time; a file with no EXIF takes its capture time from it
        modified = datetime(2001, 2, 3, 4, 5, 6, tzinfo=timezone.utc)

        asset = immich.upload(image_bytes(), "a.jpg", file_time=modified)

        assert asset.captured_at == modified

    def test_an_upload_without_a_file_time_is_stamped_now(self, immich):
        before = datetime.now(timezone.utc).replace(microsecond=0)

        asset = immich.upload(image_bytes(), "a.jpg")

        assert asset.captured_at >= before

    def test_uploading_the_same_bytes_again_returns_the_same_asset(self, immich):
        data = image_bytes()
        first = immich.upload(data, "a.jpg")

        assert immich.upload(data, "a.jpg").id == first.id

    def test_a_key_without_upload_permission_is_refused(self, server):
        server.permissions = {"asset.read", "asset.view", "asset.download"}
        immich = HttpImmich("http://immich.invalid", "test-key", transport=httpx.MockTransport(server))

        with pytest.raises(PermissionDenied):
            immich.upload(image_bytes(), "a.jpg")
        with pytest.raises(PermissionDenied):
            immich.add_to_album("mydiary uploads", [str(uuid.UUID(int=1))])


class TestAlbums:
    def test_the_album_is_created_on_first_use_and_reused_after(self, server, immich):
        a = immich.upload(image_bytes(size=(10, 10)), "a.jpg")
        b = immich.upload(image_bytes(size=(20, 20)), "b.jpg")

        immich.add_to_album("mydiary uploads", [a.id])
        immich.add_to_album("mydiary uploads", [a.id, b.id])

        assert [(x["albumName"], x["assetIds"]) for x in server.albums] == [
            ("mydiary uploads", [a.id, b.id])
        ]


def live(cls):
    cls = pytest.mark.external_api(cls)
    return pytest.mark.skipif(not LIVE, reason="set IMMICH_LIVE to run against a real Immich")(cls)


@pytest.fixture(scope="module")
def live_immich() -> HttpImmich:
    assert LIVE in ("readonly", "readwrite"), "IMMICH_LIVE is readonly or readwrite"
    return HttpImmich(os.environ["IMMICH_URL"], os.environ["IMMICH_API_KEY"], page_size=3)


@pytest.fixture(scope="module")
def live_window():
    day = os.environ.get("IMMICH_LIVE_DAY")
    if day:
        start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        return start, start + timedelta(days=1)
    end = datetime.now(timezone.utc)
    return end - timedelta(days=30), end


@pytest.fixture(scope="module")
def live_assets(live_immich, live_window) -> List[PhotoAsset]:
    assets = live_immich.list_assets(*live_window)
    if not assets:
        pytest.skip("no images in the live window; set IMMICH_LIVE_DAY")
    return assets


@live
class TestLive:
    def test_lists_a_window_with_paging(self, live_immich, live_window, live_assets):
        start, end = live_window
        assert len({a.id for a in live_assets}) == len(live_assets)
        assert all(start <= a.captured_at <= end for a in live_assets)
        one_page = HttpImmich(os.environ["IMMICH_URL"], os.environ["IMMICH_API_KEY"])
        assert {a.id for a in one_page.list_assets(start, end)} == {a.id for a in live_assets}

    def test_a_search_finds_only_the_key_owner_s_assets(self, live_immich, live_assets):
        assert {a.owner_id for a in live_assets} == {live_immich.owner_id()}

    def test_gets_an_asset_as_listed(self, live_immich, live_assets):
        assert live_immich.get_asset(live_assets[0].id) == live_assets[0]

    def test_an_unknown_id_is_not_found(self, live_immich):
        with pytest.raises(AssetNotFound):
            live_immich.get_asset(str(uuid.UUID(int=99, version=4)))

    def test_renditions_are_images(self, live_immich, live_assets):
        for asset in live_assets:
            try:
                thumb, preview = live_immich.thumbnail(asset.id), live_immich.preview(asset.id)
            except MediaNotReady:
                continue
            assert Image.open(io.BytesIO(thumb)).format == "WEBP"
            assert Image.open(io.BytesIO(preview)).format == "JPEG"
            return
        pytest.skip("no asset in the live window has its renditions yet")

    @pytest.mark.skipif(LIVE != "readonly", reason="a read-only key")
    def test_a_read_only_key_cannot_write(self, live_immich, live_assets):
        with pytest.raises(PermissionDenied):
            live_immich.upload(image_bytes(), "mydiary-contract-test.jpg")
        with pytest.raises(PermissionDenied):
            live_immich.add_to_album("mydiary contract test", [live_assets[0].id])

    @pytest.mark.skipif(LIVE != "readwrite", reason="writes to the real library")
    def test_uploads_into_an_album(self, live_immich):
        album = os.environ.get("IMMICH_LIVE_ALBUM", "mydiary contract test")
        # a fresh image each run, so Immich's duplicate check doesn't hide the upload path
        data = image_bytes(size=(64, 48 + uuid.uuid4().int % 100))
        asset = live_immich.upload(data, "mydiary-contract-test.jpg")
        live_immich.add_to_album(album, [asset.id])
        live_immich.add_to_album(album, [asset.id])
        assert live_immich.upload(data, "mydiary-contract-test.jpg").id == asset.id
