# -*- coding: utf-8 -*-

DESCRIPTION = """Disk cache for Immich photo thumbnails.

An Immich asset's id never changes and neither do its bytes, so a given
(asset id, size) is immutable: there is no invalidation. Delete the cache
directory to reset."""

import hashlib
import os
from pathlib import Path
from typing import Optional

from .db import rootdir


def get_cache_dir(subdir: str = "immich_thumbnails") -> Path:
    cache_dir = (
        Path(os.getenv("MYDIARY_CACHE_DIR") or os.path.join(rootdir, ".cache")) / subdir
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def cache_key(asset_id: str, size: str) -> str:
    return hashlib.sha256(f"{asset_id}|{size}".encode()).hexdigest()


def get_cached(key: str) -> Optional[bytes]:
    filepath = get_cache_dir() / f"{key}.img"
    if filepath.exists():
        return filepath.read_bytes()
    return None


def store(key: str, data: bytes) -> None:
    cache_dir = get_cache_dir()
    tmp_path = cache_dir / f"{key}.tmp"
    tmp_path.write_bytes(data)
    os.replace(tmp_path, cache_dir / f"{key}.img")


def sniff_media_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"
