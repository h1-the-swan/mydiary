import os
from pathlib import Path
from io import BytesIO

import pytest
from PIL import Image

from mydiary.core import get_hash_from_txt, reduce_image_size, reduce_size_recurse

IMAGE_NAME = "24-05-18 13-50-28 9143.jpg"


def test_get_hash_from_txt_deterministic():
    assert get_hash_from_txt("hello world") == get_hash_from_txt("hello world")


def test_get_hash_from_txt_differs_on_different_input():
    assert get_hash_from_txt("hello") != get_hash_from_txt("world")


def test_reduce_image_size(rootdir):
    original = Path(rootdir).joinpath("images", IMAGE_NAME).read_bytes()
    reduced = reduce_image_size(original, size=(64, 64))

    assert len(reduced) < len(original)

    im = Image.open(BytesIO(reduced))
    assert im.size[0] <= 64
    assert im.size[1] <= 64


def test_reduce_size_recurse_stays_under_threshold(rootdir):
    original = Path(rootdir).joinpath("images", IMAGE_NAME).read_bytes()
    threshold = 20000
    result = reduce_size_recurse(original, (512, 512), threshold)
    assert len(result) <= threshold


def noisy_jpeg(width: int, height: int) -> bytes:
    """A JPEG of random noise, which compresses badly, so shrinking it under a
    small threshold takes several passes."""
    im = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    out = BytesIO()
    im.save(out, format="JPEG", quality=95)
    return out.getvalue()


def test_reduce_size_recurse_decodes_once(monkeypatch):
    original = noisy_jpeg(2000, 1500)
    opens = []
    real_open = Image.open

    def counting_open(*args, **kwargs):
        opens.append(1)
        return real_open(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Image, "open", counting_open)
        result = reduce_size_recurse(original, (512, 512), 20000)

    assert len(result) <= 20000
    # more than one pass was needed: the first pass would give 512 wide
    assert Image.open(BytesIO(result)).size[0] < 512
    assert len(opens) == 1


def test_reduce_size_recurse_applies_exif_orientation():
    # orientation 6: stored landscape, displayed rotated 90° into portrait.
    # Big enough on both sides for JPEG draft mode to decode at reduced scale.
    im = Image.linear_gradient("L").resize((4000, 2400)).convert("RGB")
    exif = Image.Exif()
    exif[0x0112] = 6
    original = BytesIO()
    im.save(original, format="JPEG", exif=exif)
    result = reduce_size_recurse(original.getvalue(), (512, 512), 20000)
    width, height = Image.open(BytesIO(result)).size
    assert height > width
