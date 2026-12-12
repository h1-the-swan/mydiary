# -*- coding: utf-8 -*-
"""The port the app uses to talk to Immich, mydiary's photo library, and its HTTP adapter.

`ImmichPort` is the single seam for everything mydiary asks of Immich: listing
the images taken in a capture window, reading one asset, fetching a thumbnail
or the `preview` rendition, uploading a file, and adding assets to an album.
`HttpImmich` implements it over Immich's v3 REST API. Tests use `FakeImmich`
(tests/fake_immich.py), and `HttpImmich` has contract tests in
tests/test_immich_port.py that can also run against a real server.

Immich's responses carry the photo's coordinates and place names. `PhotoAsset`
keeps none of that, and raw responses are never logged.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, List, Literal, Optional, Protocol, runtime_checkable

import httpx
from pydantic import StringConstraints

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

# Immich's largest page for a metadata search
MAX_PAGE_SIZE = 1000

ThumbnailSize = Literal["thumbnail", "preview"]

# An Immich asset id (a UUID), for the routes to check what a client sends:
# the adapter puts ids into URL paths, where a "?" or "/" would change the
# request.
AssetId = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    ),
]


class ImmichError(Exception):
    """An Immich request failed."""


class AssetNotFound(ImmichError):
    """Immich has no asset with that id, or the key can't see it."""


class MediaNotReady(ImmichError):
    """The asset exists, but Immich hasn't generated this rendition of it yet.

    Immich answers 404 for a `preview` or `thumbnail` its thumbnail job hasn't
    reached, and doesn't render one on demand. Behind a scan backlog that can
    last hours."""


class PermissionDenied(ImmichError):
    """The API key lacks a permission the request needs. A worktree's key can't
    upload or touch albums, on purpose."""


@dataclass(frozen=True)
class PhotoAsset:
    """An Immich image, as much of it as mydiary uses. Never any location."""

    id: str
    local_capture_time: Optional[datetime]  # naive local wall-clock time (Immich's localDateTime)
    captured_at: Optional[datetime]  # the capture instant, aware
    original_filename: str
    original_path: str  # Immich's container path; never stored by mydiary
    mime_type: Optional[str]
    is_favorite: bool
    library_id: Optional[str]  # set for an external library's assets
    owner_id: str
    exif_make: Optional[str]
    exif_model: Optional[str]

    @classmethod
    def from_response(cls, data: dict) -> "PhotoAsset":
        exif = data.get("exifInfo") or {}
        local = data.get("localDateTime")
        taken = data.get("fileCreatedAt")
        return cls(
            id=data["id"],
            # localDateTime is the wall-clock time written as if it were UTC
            local_capture_time=_parse(local).replace(tzinfo=None) if local else None,
            captured_at=_parse(taken) if taken else None,
            original_filename=data["originalFileName"],
            original_path=data["originalPath"],
            mime_type=data.get("originalMimeType"),
            is_favorite=bool(data.get("isFavorite")),
            library_id=data.get("libraryId"),
            owner_id=data["ownerId"],
            exif_make=exif.get("make"),
            exif_model=exif.get("model"),
        )


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("capture window bounds must be timezone-aware")
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@runtime_checkable
class ImmichPort(Protocol):
    def list_assets(
        self, taken_after: Optional[datetime] = None, taken_before: Optional[datetime] = None
    ) -> List[PhotoAsset]:
        """Every timeline image whose capture instant is in the window (both
        bounds aware and inclusive; either may be left open), in no particular
        order. Hidden assets, such as a Live Photo's motion part, are left out."""
        ...

    def get_asset(self, asset_id: str) -> PhotoAsset:
        """One asset. `AssetNotFound` if there's none the key can see."""
        ...

    def owner_id(self) -> Optional[str]:
        """The id of the Immich user the API key belongs to: the diarist.
        None while that user has no assets."""
        ...

    def thumbnail(self, asset_id: str, size: ThumbnailSize = "thumbnail") -> bytes:
        """Immich's rendition at `size`: `thumbnail` (WebP, 250 px by default)
        or `preview` (JPEG, 1440 px). `MediaNotReady` if it isn't generated yet."""
        ...

    def preview(self, asset_id: str) -> bytes:
        """The bytes to shrink for a note: Immich's `preview`, already oriented
        and decoded from HEIC. `MediaNotReady` if it isn't generated yet."""
        ...

    def upload(
        self, data: bytes, filename: str, file_time: Optional[datetime] = None
    ) -> PhotoAsset:
        """Store a file in Immich, dated `file_time` (aware; the file's own
        modification time) or now. Bytes Immich already holds give back the
        existing asset rather than a copy."""
        ...

    def add_to_album(self, album_name: str, asset_ids: List[str]) -> None:
        """Put assets in the album with that name, creating it on first use.
        Assets already in it are fine."""
        ...


def immich_from_env() -> "HttpImmich":
    """The app's Immich, from `IMMICH_URL` and `IMMICH_API_KEY`."""
    url = os.environ.get("IMMICH_URL")
    if not url:
        raise ImmichError("IMMICH_URL is not set")
    return HttpImmich(url, os.environ.get("IMMICH_API_KEY", ""))


class HttpImmich:
    """`ImmichPort` over Immich's REST API, with one shared client.

    `httpx.Client` is safe to share between threads, so the threads preparing
    photos for a note can share one instance."""

    def __init__(
        self,
        url: str,
        api_key: str,
        transport: Optional[httpx.BaseTransport] = None,
        page_size: int = MAX_PAGE_SIZE,
        timeout: float = 30,
    ) -> None:
        self.page_size = page_size
        self._owner_id: Optional[str] = None
        self.client = httpx.Client(
            base_url=f"{url.rstrip('/')}/api",
            headers={"x-api-key": api_key, "Accept": "application/json"},
            transport=transport,
            timeout=timeout,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=10),
        )

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            r = self.client.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise ImmichError(f"{method} {path}: {type(e).__name__}") from e
        if r.is_success:
            return r
        # only Immich's own message: the body of an error carries no asset data
        try:
            message = r.json().get("message")
        except ValueError:
            message = None
        detail = f"{method} {path}: {r.status_code} {message or r.reason_phrase}"
        if r.status_code == 403:
            raise PermissionDenied(detail)
        # Immich answers 400 "Not found or no asset.read access" for an id it
        # doesn't have, and 404 "Asset media not found" for a missing rendition
        if r.status_code == 400 and (message or "").startswith("Not found"):
            raise AssetNotFound(detail)
        if r.status_code == 404 and path.endswith("/thumbnail"):
            raise MediaNotReady(detail)
        raise ImmichError(detail)

    def list_assets(
        self, taken_after: Optional[datetime] = None, taken_before: Optional[datetime] = None
    ) -> List[PhotoAsset]:
        query = {"type": "IMAGE", "visibility": "timeline", "withExif": True, "size": self.page_size}
        if taken_after is not None:
            query["takenAfter"] = _iso(taken_after)
        if taken_before is not None:
            query["takenBefore"] = _iso(taken_before)
        assets: List[PhotoAsset] = []
        page: Optional[str] = "1"
        while page is not None:
            result = self._request("POST", "/search/metadata", json={**query, "page": int(page)})
            found = result.json()["assets"]
            assets.extend(PhotoAsset.from_response(item) for item in found["items"])
            page = found.get("nextPage")
        return assets

    def owner_id(self) -> Optional[str]:
        # the keys can't read users/me, but a metadata search only finds the
        # key owner's own assets, so any asset it finds names the owner
        if self._owner_id is None:
            found = self._request("POST", "/search/metadata", json={"size": 1, "page": 1})
            items = found.json()["assets"]["items"]
            self._owner_id = items[0]["ownerId"] if items else None
        return self._owner_id

    def get_asset(self, asset_id: str) -> PhotoAsset:
        return PhotoAsset.from_response(self._request("GET", f"/assets/{asset_id}").json())

    def thumbnail(self, asset_id: str, size: ThumbnailSize = "thumbnail") -> bytes:
        return self._request("GET", f"/assets/{asset_id}/thumbnail", params={"size": size}).content

    def preview(self, asset_id: str) -> bytes:
        return self.thumbnail(asset_id, size="preview")

    def upload(
        self, data: bytes, filename: str, file_time: Optional[datetime] = None
    ) -> PhotoAsset:
        # Immich wants the file's dates; it prefers the EXIF capture time
        # anyway, and an Upload has no Capture Time in mydiary
        when = _iso(file_time or datetime.now(timezone.utc))
        r = self._request(
            "POST",
            "/assets",
            data={"fileCreatedAt": when, "fileModifiedAt": when, "filename": filename},
            files={"assetData": (filename, data)},
        )
        return self.get_asset(r.json()["id"])

    def add_to_album(self, album_name: str, asset_ids: List[str]) -> None:
        albums = self._request("GET", "/albums").json()
        album = next((a for a in albums if a["albumName"] == album_name), None)
        if album is None:
            self._request("POST", "/albums", json={"albumName": album_name, "assetIds": asset_ids})
            return
        results = self._request("PUT", f"/albums/{album['id']}/assets", json={"ids": asset_ids}).json()
        failed = [r for r in results if not r["success"] and r.get("error") != "duplicate"]
        if failed:
            raise ImmichError(
                f"adding to album {album_name!r}: "
                + ", ".join(f"{r['id']}: {r.get('error')}" for r in failed)
            )
