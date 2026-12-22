"""Colour filters for photographed document pages.

The document filters estimate the paper colour block by block, build a smooth
background (shading) map from it, then map every pixel's distance to that
background through cosine tone curves, so paper turns white regardless of
uneven light. The photo filter is a linear black/white point stretch. Black &
white adds a global threshold on top of the "clear" result.

All images are RGB ``uint8`` arrays. Gray output is returned as RGB too so the
rest of the pipeline only ever handles one layout.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum

import cv2
import numpy as np

#: Intensity range of 8-bit channels.
MAX_LEVEL = 255
#: Resolution of the ratio tone curve.
RATIO_STEPS = 2000
#: Bound temporary arrays during tone mapping, even for full-resolution phone photos.
TONE_STRIP_ROWS = 128
#: Aim for roughly this many pixels per background block.
PIXELS_PER_BLOCK = 8000
#: Minimum background block edge length (one is added to it).
MIN_BLOCK_EDGE = 14
#: Kernel of the Gaussian blur that smooths the block background map.
BACKGROUND_BLUR_KERNEL = (9, 9)
#: Percentiles used to estimate the photo filter's black and white points.
AUTO_BLACK_PERCENTILE = 1.0
AUTO_WHITE_PERCENTILE = 99.0


class FilterMode(StrEnum):
    """Available page filters."""

    ORIGINAL = "original"
    PHOTO = "photo"
    DOCUMENT = "document"
    CLEAR = "clear"
    BLACK_WHITE = "black_white"


@dataclass(frozen=True)
class FilterSettings:
    """User-adjustable filter parameters with tuned defaults.

    Attributes:
        mode: Which filter to apply.
        grayscale: Convert the result to gray (ignored for black & white).
        soft_contrast: Exponent of the "document" difference curve (default 0.8).
        hard_contrast: Exponent of the "clear" difference curve (default 0.625).
        ink_darkness: Exponent of the ink ratio curve; lower = darker ink (default 0.7).
        edge_sharpening: Laplacian value at which "document" switches fully to the hard
            curve; lower = crisper text edges (default 50).
        paper_min_brightness: Minimum channel value for a block to count as paper (default 80).
        paper_max_tint: Maximum channel spread for a block to count as paper (default 60).
        black_point: Photo filter input level mapped to black, or None for automatic.
        white_point: Photo filter input level mapped to white, or None for automatic.
        bw_threshold: Gray level separating black from white in black & white mode.
    """

    mode: FilterMode = FilterMode.DOCUMENT
    grayscale: bool = False
    soft_contrast: float = 0.8
    hard_contrast: float = 0.625
    ink_darkness: float = 0.7
    edge_sharpening: float = 50.0
    paper_min_brightness: int = 80
    paper_max_tint: int = 60
    black_point: int | None = None
    white_point: int | None = None
    bw_threshold: int = 150

    def with_mode(self, mode: FilterMode) -> FilterSettings:
        """Return a copy with another filter mode."""
        return replace(self, mode=mode)


def apply_filter(rgb: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Apply the filter described by ``settings`` to an RGB image."""
    match settings.mode:
        case FilterMode.ORIGINAL:
            result = rgb
        case FilterMode.PHOTO:
            result = enhance_photo(rgb, settings.black_point, settings.white_point)
        case FilterMode.DOCUMENT | FilterMode.CLEAR:
            result = enhance_document(rgb, settings)
        case FilterMode.BLACK_WHITE:
            return black_and_white(rgb, settings)
    if settings.grayscale:
        return to_gray_rgb(result)
    return result


def to_gray_rgb(rgb: np.ndarray) -> np.ndarray:
    """Convert to gray but keep three channels."""
    return cv2.cvtColor(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.COLOR_GRAY2RGB)


# --- Photo filter -----------------------------------------------------------------------------


def estimate_levels(rgb: np.ndarray) -> tuple[int, int]:
    """Estimate black and white points from the luminance histogram."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    black, white = np.percentile(gray, [AUTO_BLACK_PERCENTILE, AUTO_WHITE_PERCENTILE])
    return int(black), int(white)


def enhance_photo(rgb: np.ndarray, black_point: int | None, white_point: int | None) -> np.ndarray:
    """Stretch levels linearly so ``black_point`` becomes 0 and ``white_point`` 255."""
    black, white = black_point, white_point
    if black is None or white is None:
        auto_black, auto_white = estimate_levels(rgb)
        black = auto_black if black is None else black
        white = auto_white if white is None else white
    if white <= black:
        return rgb
    levels = np.arange(MAX_LEVEL + 1, dtype=np.float32)
    lut = np.clip((levels - black) / (white - black) * MAX_LEVEL + 0.5, 0, MAX_LEVEL).astype(np.uint8)
    return cv2.LUT(rgb, lut)


# --- Black & white ----------------------------------------------------------------------------


def black_and_white(rgb: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Clean the page with the clear filter, then threshold it to pure black and white."""
    cleaned = enhance_document(rgb, settings.with_mode(FilterMode.CLEAR))
    gray = cv2.cvtColor(cleaned, cv2.COLOR_RGB2GRAY)
    _, binary = cv2.threshold(gray, settings.bw_threshold, MAX_LEVEL, cv2.THRESH_BINARY)
    return cv2.cvtColor(binary, cv2.COLOR_GRAY2RGB)


# --- Document filters ---------------------------------------------------------------------------


def cosine_curve(steps: int, exponent: float) -> np.ndarray:
    """Return the S-curve ``(1 - cos(pi * (i/steps)^exponent)) / 2 * steps`` for i in 0..steps."""
    x = np.arange(steps + 1, dtype=np.float64) / steps
    return ((1.0 - np.cos(np.pi * x**exponent)) * 0.5 * steps).astype(np.int32)


def block_edge(height: int, width: int) -> int:
    """Return the edge length of the square blocks used to sample the paper colour."""
    return max(MIN_BLOCK_EDGE, int(math.sqrt((height * width) // PIXELS_PER_BLOCK))) + 1


def block_modes(rgb: np.ndarray, edge: int) -> np.ndarray:
    """Return the most frequent value per channel for each block, shape (rows, cols, 3)."""
    height, width, _ = rgb.shape
    rows, cols = height // edge + 1, width // edge + 1
    offsets = ((np.arange(height) // edge)[:, None] * cols + (np.arange(width) // edge)[None, :]) * (MAX_LEVEL + 1)
    modes = np.empty((rows * cols, 3), dtype=np.int32)
    for channel in range(3):
        keys = offsets + rgb[..., channel]
        histogram = np.bincount(keys.ravel(), minlength=rows * cols * (MAX_LEVEL + 1)).reshape(rows * cols, MAX_LEVEL + 1)
        modes[:, channel] = np.argmax(histogram, axis=1)
    # Retain the empty border used for smoothing when an edge is an exact multiple.
    if height % edge == 0:
        modes[-cols:] = -1
    if width % edge == 0:
        modes[cols - 1 :: cols] = -1
    return modes.reshape(rows, cols, 3)


def paper_mask(colors: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Return which colours (…, 3) look like paper: bright enough and nearly neutral."""
    red, green, blue = (colors[..., channel] for channel in range(3))
    bright = (red >= settings.paper_min_brightness) & (green >= settings.paper_min_brightness) & (blue >= settings.paper_min_brightness)
    spread = colors.max(axis=-1) - colors.min(axis=-1)
    return bright & (spread <= settings.paper_max_tint) & (colors.min(axis=-1) >= 0)


def keep_main_paper_region(modes: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Invalidate (set to -1) every block outside the largest connected paper region.

    Ink-covered or off-page blocks must not count as background, so only the
    main connected area of paper-like blocks is kept.
    """
    paper = paper_mask(modes, settings).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(paper, connectivity=4)
    result = modes.copy()
    if count <= 1:
        result[paper == 0] = -1
        return result
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    result[labels != largest] = -1
    return result


def fill_invalid_blocks(modes: np.ndarray) -> np.ndarray:
    """Replace invalid blocks with the mean of the valid blocks on the nearest surrounding ring.

    Without any valid block the page is assumed to be white.
    """
    valid = modes[..., 0] >= 0
    if not valid.any():
        return np.full_like(modes, MAX_LEVEL)
    if valid.all():
        return modes
    # Chessboard distance gives the first square containing paper. All paper
    # inside it lies on the outer ring, so four integral lookups give its sum.
    row, col = np.nonzero(~valid)
    radius = cv2.distanceTransform((~valid).astype(np.uint8), cv2.DIST_C, 3)[row, col].astype(np.intp)
    top, left = np.maximum(0, row - radius), np.maximum(0, col - radius)
    bottom = np.minimum(valid.shape[0], row + radius + 1)
    right = np.minimum(valid.shape[1], col + radius + 1)

    def square_sums(values: np.ndarray) -> np.ndarray:
        integral = cv2.integral(values.astype(np.uint8))
        return integral[bottom, right] - integral[top, right] - integral[bottom, left] + integral[top, left]

    filled = modes.copy()
    filled[row, col] = square_sums(np.maximum(modes, 0)) // square_sums(valid)[:, None]
    return filled


def background_map(rgb: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Return the smooth local paper colour at each pixel."""
    height, width, _ = rgb.shape
    modes = block_modes(rgb, block_edge(height, width))
    paper_blocks = keep_main_paper_region(modes, settings)
    filled = fill_invalid_blocks(paper_blocks).astype(np.uint8)
    smooth = cv2.GaussianBlur(filled, BACKGROUND_BLUR_KERNEL, 0)
    return cv2.resize(smooth, (width, height), interpolation=cv2.INTER_CUBIC)


def enhance_document(rgb: np.ndarray, settings: FilterSettings) -> np.ndarray:
    """Map paper to white and darken ink relative to the local background.

    Only blocks passing the brightness and tint limits contribute to the paper
    estimate. Their mean passes the same limits, so the target is always white.
    Saturating subtraction maps anything brighter than the paper to zero ink.
    """
    background = background_map(rgb, settings)
    ink = cv2.subtract(background, rgb)
    contrast = _contrast_table(settings)
    tone = _tone_table(settings.ink_darkness)
    edges = _edge_strength(rgb)[..., None] if settings.mode is FilterMode.DOCUMENT else None
    output = np.empty_like(rgb)
    for start in range(0, len(rgb), TONE_STRIP_ROWS):
        rows = slice(start, start + TONE_STRIP_ROWS)
        curved = contrast[MAX_LEVEL][ink[rows]] if edges is None else _look_up(contrast, edges[rows], ink[rows])
        output[rows] = _look_up(tone, background[rows], curved)
    return output


def _contrast_table(settings: FilterSettings) -> np.ndarray:
    """Return the curved ink level for every (edge strength, ink level); the last row is the pure hard curve."""
    hard = cosine_curve(MAX_LEVEL, settings.hard_contrast)
    soft = cosine_curve(MAX_LEVEL, settings.soft_contrast)
    weight = np.minimum(1.0, np.arange(MAX_LEVEL + 1) / max(settings.edge_sharpening, 1.0))[:, None]
    return (soft + (hard - soft) * weight).astype(np.uint8)


def _tone_table(ink_darkness: float) -> np.ndarray:
    """Return the output level for every (background level, curved ink level)."""
    levels = MAX_LEVEL - cosine_curve(RATIO_STEPS, ink_darkness) * MAX_LEVEL // RATIO_STEPS
    background = np.maximum(np.arange(MAX_LEVEL + 1), 1)[:, None]
    ratio = np.arange(MAX_LEVEL + 1)[None, :] * RATIO_STEPS // background
    return levels[np.minimum(ratio, RATIO_STEPS)].astype(np.uint8)


def _look_up(table: np.ndarray, rows: np.ndarray, columns: np.ndarray) -> np.ndarray:
    """Return ``table[rows, columns]`` for 8-bit indices; one combined 16-bit index is much faster."""
    return table.ravel().take((rows.astype(np.uint16) << 8) | columns)


def _edge_strength(rgb: np.ndarray) -> np.ndarray:
    """Return the 8-bit Laplacian edge strength of each pixel."""
    gray = cv2.medianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 3)
    return cv2.Laplacian(gray, cv2.CV_8U, ksize=3)
