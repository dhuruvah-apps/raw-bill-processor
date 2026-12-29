"""Prepare bill photos before extraction: fix orientation, flatten transparency, straighten, boost contrast.

Phone photos are often sideways (EXIF orientation), slightly rotated, low-contrast and far larger than the
model needs. Cleaning them up makes handwritten and printed bills easier to read and uploads faster.
If anything goes wrong the original image is used unchanged.
"""
from __future__ import annotations

import logging

import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)
MAX_SIDE = 2400
SKEW_LIMIT_DEG = 10.0
MIN_SKEW_DEG = 0.5
MIN_SKEW_GAIN = 1.1  # the straightened page must line up at least 10% better to be worth rotating
ANALYSIS_WIDTH = 700


def _flatten(img: Image.Image) -> Image.Image:
    """Convert to RGB, putting transparent areas on white (they would otherwise turn black)."""
    if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img.convert("RGB")


def _ink_mask(img: Image.Image) -> Image.Image:
    """Small black-and-white picture where text and lines are white, for measuring skew quickly."""
    gray = ImageOps.grayscale(img)
    if gray.width > ANALYSIS_WIDTH:
        height = max(1, round(gray.height * ANALYSIS_WIDTH / gray.width))
        gray = gray.resize((ANALYSIS_WIDTH, height), Image.Resampling.BILINEAR)
    pixels = np.asarray(gray, dtype=np.float32)
    ink = pixels < pixels.mean() - 0.5 * pixels.std()
    return Image.fromarray((ink * 255).astype(np.uint8))


def _alignment_score(mask: Image.Image, angle: float) -> float:
    """Higher when text lines are horizontal: rows then alternate sharply between ink and gaps."""
    rotated = mask.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=0)
    row_ink = np.asarray(rotated, dtype=np.float32).sum(axis=1)
    return float(np.sum(np.diff(row_ink) ** 2))


def estimate_skew(img: Image.Image) -> float:
    """Degrees (counter-clockwise) to rotate the image so its text lines become horizontal; 0 if unsure."""
    mask = _ink_mask(img)
    base = _alignment_score(mask, 0.0)

    coarse = np.arange(-SKEW_LIMIT_DEG, SKEW_LIMIT_DEG + 0.01, 1.0)
    best = max(coarse, key=lambda angle: _alignment_score(mask, float(angle)))
    fine = np.arange(best - 1.0, best + 1.01, 0.25)
    best = max(fine, key=lambda angle: _alignment_score(mask, float(angle)))
    best_score = _alignment_score(mask, float(best))

    if best_score <= 0 or abs(best) < MIN_SKEW_DEG or best_score < base * MIN_SKEW_GAIN:
        return 0.0
    return float(best)


def prepare_image(img: Image.Image) -> Image.Image:
    """Return a cleaned-up copy of a bill image. The input image is not modified or closed."""
    try:
        prepared = ImageOps.exif_transpose(img) or img
        prepared = _flatten(prepared)
        if max(prepared.size) > MAX_SIDE:
            prepared.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)

        angle = estimate_skew(prepared)
        if angle:
            prepared = prepared.rotate(
                angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255)
            )
        return ImageOps.autocontrast(prepared, cutoff=1, preserve_tone=True)
    except Exception:
        logger.warning("Could not clean up the image; using the original", exc_info=True)
        return img.copy()
