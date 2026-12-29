"""Tests for bill image preparation."""
from __future__ import annotations

import io
from types import SimpleNamespace
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw

from gst_auto.core import app_settings
from gst_auto.pipeline import image_prep, intake

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from google.genai import types


def _bill(size: tuple[int, int] = (900, 1200)) -> Image.Image:
    """White page with rows of dark 'text' blocks, like a printed bill."""
    page = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(page)
    for top in range(80, size[1] - 80, 38):
        for left in range(60, size[0] - 60, 52):
            draw.rectangle((left, top, left + 36, top + 16), fill=(20, 20, 20))
    return page


def test_exif_orientation_is_applied() -> None:
    image = Image.new("RGB", (120, 60), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # stored rotated: must be turned upright
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    buffer.seek(0)

    with Image.open(buffer) as photo:
        prepared = image_prep.prepare_image(photo)

    assert prepared.size == (60, 120)


def test_large_photos_are_capped_and_small_ones_are_not_enlarged() -> None:
    big = image_prep.prepare_image(Image.new("RGB", (4800, 3200), "white"))
    small = image_prep.prepare_image(Image.new("RGB", (400, 300), "white"))

    assert max(big.size) == image_prep.MAX_SIDE
    assert big.size[0] / big.size[1] == 1.5
    assert small.size == (400, 300)


def test_transparent_images_are_flattened_onto_white() -> None:
    clear = Image.new("RGBA", (50, 50), (0, 0, 0, 0))

    prepared = image_prep.prepare_image(clear)

    assert prepared.mode == "RGB"
    assert prepared.getpixel((25, 25)) == (255, 255, 255)


def test_tilted_bill_is_straightened() -> None:
    tilted = _bill().rotate(4.0, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
    assert abs(image_prep.estimate_skew(tilted) + 4.0) < 0.75

    straightened = image_prep.prepare_image(tilted)

    assert abs(image_prep.estimate_skew(straightened)) < 0.75


def test_straight_and_blank_pages_are_left_unrotated() -> None:
    assert image_prep.estimate_skew(_bill()) == 0.0
    assert image_prep.estimate_skew(Image.new("RGB", (600, 800), "white")) == 0.0


def test_low_contrast_photo_is_stretched() -> None:
    dull = Image.new("RGB", (200, 200), (180, 180, 180))
    ImageDraw.Draw(dull).rectangle((50, 50, 150, 150), fill=(120, 120, 120))

    prepared = image_prep.prepare_image(dull)

    gray = np.asarray(prepared.convert("L"))
    assert int(gray.max()) - int(gray.min()) > 60


def test_input_image_is_not_modified_or_closed() -> None:
    original = _bill((300, 400))

    image_prep.prepare_image(original)

    assert original.size == (300, 400)
    original.load()  # raises if it had been closed


def test_gemini_receives_the_prepared_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "bill.png"
    Image.new("RGB", (4000, 3000), "white").save(source)
    sent: list[types.Content] = []

    class FakeModels:
        def generate_content(self, *, contents: list[types.Content], **_: object) -> SimpleNamespace:
            sent.extend(contents)
            return SimpleNamespace(text="{}")

    class FakeClient:
        models = FakeModels()

    monkeypatch.setattr(intake, "get_ai_client", lambda: FakeClient())
    app_settings.save({"ai_delay_seconds": 0})

    intake.call_gemini_with_retry(image_path=source)

    (content,) = sent
    assert content.role == "user"
    prompt, picture = content.parts or (None, None)
    assert prompt is not None
    assert prompt.text == intake.EXTRACTION_PROMPT
    assert picture is not None
    assert picture.inline_data is not None
    assert picture.inline_data.mime_type == "image/png"
    assert picture.inline_data.data is not None
    with Image.open(io.BytesIO(picture.inline_data.data)) as received:
        assert max(received.size) == image_prep.MAX_SIDE
