# -*- coding: utf-8 -*-
"""An in-memory Immich that implements the whole ImmichPort.

It serves generated images under made-up ids and names, never real photos.
Like `InMemoryJoplin`, it shares no code with `HttpImmich`, so a method
missing here fails with AttributeError instead of falling through to HTTP."""

import hashlib
import io
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from PIL import Image

from mydiary.immich_port import AssetNotFound, MediaNotReady, PermissionDenied, PhotoAsset

OWNER_ID = "0b0e0000-0000-4000-8000-000000000001"


def generated_image(fmt: str = "JPEG", size=(64, 48), colour=(120, 160, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, format=fmt)
    return buf.getvalue()


class FakeImmich:
    """Beyond the port, tests get `assets`, `originals` (asset id -> bytes),
    `albums` (name -> asset ids) and `uploads` (asset ids, in order), plus
    `add` to seed an asset, `no_previews` for assets whose renditions aren't
    generated yet, `previews_pending` (asset id -> how many more requests miss
    before they are), `read_only` for a key without write permissions, and
    `list_calls` (how many times `list_assets` ran)."""

    def __init__(self, read_only: bool = False) -> None:
        self.assets: Dict[str, PhotoAsset] = {}
        self.originals: Dict[str, bytes] = {}
        self.albums: Dict[str, List[str]] = {}
        self.uploads: List[str] = []
        self.no_previews: set = set()
        self.previews_pending: Dict[str, int] = {}
        self.read_only = read_only
        self.list_calls = 0

    def add(
        self,
        *,
        id: Optional[str] = None,
        local_capture_time: Optional[datetime] = None,
        captured_at: Optional[datetime] = None,
        original_filename: str = "IMG_0001.HEIC",
        original_path: Optional[str] = None,
        mime_type: str = "image/jpeg",
        is_favorite: bool = False,
        library_id: Optional[str] = None,
        owner_id: str = OWNER_ID,
        exif_make: Optional[str] = "Apple",
        exif_model: Optional[str] = "iPhone 16",
    ) -> PhotoAsset:
        asset_id = id or str(uuid.uuid4())
        if captured_at is None and local_capture_time is not None:
            captured_at = local_capture_time.replace(tzinfo=timezone.utc)
        asset = PhotoAsset(
            id=asset_id,
            local_capture_time=local_capture_time,
            captured_at=captured_at,
            original_filename=original_filename,
            original_path=original_path or f"/data/upload/{owner_id}/{original_filename}",
            mime_type=mime_type,
            is_favorite=is_favorite,
            library_id=library_id,
            owner_id=owner_id,
            exif_make=exif_make,
            exif_model=exif_model,
        )
        self.assets[asset_id] = asset
        return asset

    def _require(self, asset_id: str) -> PhotoAsset:
        if asset_id not in self.assets:
            raise AssetNotFound(asset_id)
        return self.assets[asset_id]

    def list_assets(
        self, taken_after: Optional[datetime] = None, taken_before: Optional[datetime] = None
    ) -> List[PhotoAsset]:
        self.list_calls += 1
        return [
            a
            for a in self.assets.values()
            if (taken_after is None or (a.captured_at and a.captured_at >= taken_after))
            and (taken_before is None or (a.captured_at and a.captured_at <= taken_before))
        ]

    def get_asset(self, asset_id: str) -> PhotoAsset:
        return self._require(asset_id)

    def owner_id(self) -> Optional[str]:
        # the key's user, as long as it has any assets
        return OWNER_ID if any(a.owner_id == OWNER_ID for a in self.assets.values()) else None

    def thumbnail(self, asset_id: str, size: str = "thumbnail") -> bytes:
        self._require(asset_id)
        if asset_id in self.no_previews:
            raise MediaNotReady(asset_id)
        if self.previews_pending.get(asset_id):
            self.previews_pending[asset_id] -= 1
            raise MediaNotReady(asset_id)
        # a colour of its own, so different assets never share bytes (and with
        # them a Joplin resource id)
        colour = tuple(hashlib.md5(asset_id.encode()).digest()[:3])
        if size == "preview":
            return generated_image("JPEG", size=(144, 108), colour=colour)
        return generated_image("WEBP", size=(25, 19), colour=colour)

    def preview(self, asset_id: str) -> bytes:
        return self.thumbnail(asset_id, size="preview")

    def upload(
        self, data: bytes, filename: str, file_time: Optional[datetime] = None
    ) -> PhotoAsset:
        if self.read_only:
            raise PermissionDenied("Missing required permission: asset.upload")
        for asset_id, existing in self.originals.items():
            if existing == data:
                return self.assets[asset_id]
        when = file_time or datetime.now(timezone.utc)
        asset = self.add(
            original_filename=filename,
            exif_make=None,
            exif_model=None,
            # with no EXIF date, Immich takes the capture time from the file's dates
            local_capture_time=when.replace(tzinfo=None),
            captured_at=when,
        )
        self.originals[asset.id] = data
        self.uploads.append(asset.id)
        return asset

    def add_to_album(self, album_name: str, asset_ids: List[str]) -> None:
        if self.read_only:
            raise PermissionDenied("Missing required permission: album.read")
        album = self.albums.setdefault(album_name, [])
        album.extend(i for i in asset_ids if i not in album)
