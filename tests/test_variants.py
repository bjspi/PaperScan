"""Filter variants: presets, sweeps, text overrides, and AI rating parsing."""

from __future__ import annotations

import pytest

from paperscan.analysis.variant_rating import rating_from_json
from paperscan.analysis.vision import AnalysisError, extract_json
from paperscan.imaging.filter_variants import (
    MAX_VARIANTS,
    VariantError,
    filter_values,
    preset_variants,
    sweep_variants,
    with_filter_values,
)
from paperscan.imaging.filters import FilterMode, FilterSettings


def test_sweep_keeps_the_base_and_varies_one_field() -> None:
    base = FilterSettings(mode=FilterMode.BLACK_WHITE)
    variants = sweep_variants(base, "bw_threshold", ["120", "160"])
    assert [variant.settings.bw_threshold for variant in variants] == [120, 160]
    assert all(variant.settings.mode is FilterMode.BLACK_WHITE for variant in variants)


def test_sweep_is_limited() -> None:
    with pytest.raises(VariantError):
        sweep_variants(FilterSettings(), "bw_threshold", [str(value) for value in range(MAX_VARIANTS + 1)])


@pytest.mark.parametrize("values", [{"nope": "1"}, {"bw_threshold": "dark"}, {"mode": "sepia"}])
def test_invalid_text_values_are_rejected(values: dict[str, str]) -> None:
    with pytest.raises(VariantError):
        with_filter_values(FilterSettings(), values)


def test_comparison_settings_can_be_replayed_on_the_cli() -> None:
    for variant in preset_variants():
        assert with_filter_values(FilterSettings(), filter_values(variant.settings)) == variant.settings
    manual = with_filter_values(FilterSettings(black_point=5), {"black_point": "auto", "white_point": "210"})
    assert manual == FilterSettings(white_point=210)


def test_rating_is_validated() -> None:
    rating = rating_from_json(extract_json('Sure! {"best": 2, "scores": {"1": 6, "2": 9}, "reason": "cleanest"}'), 3)
    assert (rating.best, rating.scores, rating.reason) == (2, {1: 6.0, 2: 9.0}, "cleanest")
    with pytest.raises(AnalysisError):
        rating_from_json({"best": 7}, 3)
