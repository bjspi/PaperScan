from __future__ import annotations

import numpy as np
import pytest

from paperscan.imaging.border_detection import DetectionSource, detect_page
from paperscan.imaging.filters import FilterMode, FilterSettings, apply_filter, fill_invalid_blocks
from paperscan.imaging.geometry import Quad, order_corners


def test_rotated_page_keeps_four_distinct_corners() -> None:
    diamond = np.array([[0, 50], [50, 100], [100, 50], [50, 0]])
    assert Quad.from_array(order_corners(diamond)).area() == 5000


def test_contour_detection_finds_the_page(document_photo: np.ndarray) -> None:
    detection = detect_page(document_photo, None)
    assert detection.source is DetectionSource.CONTOUR
    assert detection.quad.top_left.x == pytest.approx(150, abs=15)
    assert detection.quad.bottom_right.y == pytest.approx(1080, abs=15)


def test_detect_page_falls_back_to_full_image() -> None:
    blank = np.full((300, 200, 3), 128, np.uint8)
    detection = detect_page(blank, None)
    assert detection.source is DetectionSource.FULL_IMAGE
    assert detection.quad == Quad.full_image(200, 300)


def test_missing_background_averages_only_the_nearest_paper_blocks() -> None:
    blocks = np.full((5, 5, 3), -1, np.int32)
    blocks[0, 2], blocks[2, 2], blocks[3, 0] = 100, 200, 240
    filled = fill_invalid_blocks(blocks)
    assert filled[0, 0].tolist() == [150, 150, 150]
    assert filled[4, 0].tolist() == [240, 240, 240]


@pytest.mark.parametrize("mode", [FilterMode.DOCUMENT, FilterMode.CLEAR])
def test_document_filters_flatten_shading(document_photo: np.ndarray, mode: FilterMode) -> None:
    page = document_photo[200:1000, 200:700]
    result = apply_filter(page, FilterSettings(mode=mode))
    paper = result[result.mean(axis=2) > 128]
    assert paper.mean() > 245  # the shaded paper became white everywhere
    assert result.min() < 80  # ink stays dark


def test_black_white_is_binary(document_photo: np.ndarray) -> None:
    result = apply_filter(document_photo[200:1000, 200:700], FilterSettings(mode=FilterMode.BLACK_WHITE))
    assert set(np.unique(result)) <= {0, 255}


def test_grayscale_keeps_three_channels(document_photo: np.ndarray) -> None:
    result = apply_filter(document_photo, FilterSettings(mode=FilterMode.ORIGINAL, grayscale=True))
    assert result.shape == document_photo.shape
    assert np.array_equal(result[..., 0], result[..., 1])


def test_photo_filter_stretches_levels() -> None:
    ramp = np.tile(np.arange(50, 200, dtype=np.uint8), (10, 1))[..., None].repeat(3, axis=2)
    result = apply_filter(ramp, FilterSettings(mode=FilterMode.PHOTO, black_point=50, white_point=199))
    assert result.min() == 0
    assert result.max() == 255
