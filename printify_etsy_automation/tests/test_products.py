"""Tests for products.py — variant building, scaling, resolution checks."""

import pytest

from printify_etsy_automation.products import (
    build_variants,
    check_resolution,
    compute_scale,
    extract_placeholder_size,
    DEFAULT_SIZE_UPCHARGES,
)


# ── Fixtures ─────────────────────────────────────────────────────────

FAKE_VARIANTS = [
    {"id": 1, "title": "S / Black"},
    {"id": 2, "title": "M / Black"},
    {"id": 3, "title": "L / White"},
    {"id": 4, "title": "XL / White"},
    {"id": 5, "title": "2XL / Black"},
    {"id": 6, "title": "3XL / Navy"},
    {"id": 7, "title": "M / Navy"},
]


# ── build_variants ───────────────────────────────────────────────────

class TestBuildVariants:
    def test_all_enabled_by_default(self):
        result = build_variants(FAKE_VARIANTS, 2499)
        assert all(v["is_enabled"] for v in result)
        assert len(result) == len(FAKE_VARIANTS)

    def test_default_keyword_marks_first_match(self):
        result = build_variants(FAKE_VARIANTS, 2499, default_keyword="M")
        defaults = [v for v in result if v.get("is_default")]
        assert len(defaults) == 1
        assert defaults[0]["id"] == 2  # first "M" variant

    def test_fallback_default_when_keyword_misses(self):
        result = build_variants(FAKE_VARIANTS, 2499, default_keyword="4XL")
        defaults = [v for v in result if v.get("is_default")]
        assert len(defaults) == 1
        assert defaults[0]["id"] == 1  # first variant

    def test_color_filter(self):
        result = build_variants(FAKE_VARIANTS, 2499, colors=["Black"])
        enabled = [v for v in result if v["is_enabled"]]
        assert len(enabled) == 3  # S/Black, M/Black, 2XL/Black

    def test_size_filter(self):
        result = build_variants(FAKE_VARIANTS, 2499, sizes=["S", "M"])
        enabled = [v for v in result if v["is_enabled"]]
        assert len(enabled) == 3  # S/Black, M/Black, M/Navy

    def test_color_and_size_filter_combined(self):
        result = build_variants(
            FAKE_VARIANTS, 2499, colors=["Black"], sizes=["S", "M"]
        )
        enabled = [v for v in result if v["is_enabled"]]
        assert len(enabled) == 2  # S/Black, M/Black

    def test_default_upcharges(self):
        result = build_variants(FAKE_VARIANTS, 2499)
        prices = {v["id"]: v["price"] for v in result}
        assert prices[1] == 2499   # S — base price
        assert prices[2] == 2499   # M — base price
        assert prices[5] == 2699   # 2XL — +$2
        assert prices[6] == 2899   # 3XL — +$4

    def test_no_upcharges(self):
        result = build_variants(FAKE_VARIANTS, 2499, size_upcharges={})
        prices = {v["id"]: v["price"] for v in result}
        assert all(p == 2499 for p in prices.values())

    def test_custom_upcharges(self):
        result = build_variants(
            FAKE_VARIANTS, 2000, size_upcharges={"XL": 100, "2XL": 300}
        )
        prices = {v["id"]: v["price"] for v in result}
        assert prices[4] == 2100   # XL — +$1
        assert prices[5] == 2300   # 2XL — +$3
        assert prices[6] == 2000   # 3XL — no upcharge in custom map

    def test_default_falls_to_first_enabled(self):
        """When filter excludes the default_keyword match, fallback to first enabled."""
        result = build_variants(
            FAKE_VARIANTS, 2499,
            default_keyword="M",
            colors=["Navy"],
            sizes=["3XL"],
        )
        # Only 3XL/Navy is enabled, so it should be the default
        defaults = [v for v in result if v.get("is_default")]
        assert len(defaults) == 1
        assert defaults[0]["id"] == 6

    def test_empty_variants(self):
        result = build_variants([], 2499)
        assert result == []


# ── compute_scale ────────────────────────────────────────────────────

class TestComputeScale:
    def test_exact_match_returns_1(self):
        assert compute_scale(3000, 4000, 3000, 4000) == 1.0

    def test_contain_wider_image(self):
        # Image is wider than area → fit to width → scale 1.0
        scale = compute_scale(6000, 4000, 3000, 4000)
        assert scale == 1.0

    def test_contain_taller_image(self):
        # Image is taller than area → fit to height → scale < 1.0
        scale = compute_scale(2000, 6000, 3000, 4000)
        assert 0 < scale < 1.0

    def test_cover_wider_image(self):
        scale = compute_scale(6000, 4000, 3000, 4000, fit="cover")
        assert scale > 1.0

    def test_fill_width_always_1(self):
        scale = compute_scale(1000, 5000, 3000, 4000, fit="fill_width")
        assert scale == 1.0


# ── check_resolution ────────────────────────────────────────────────

class TestCheckResolution:
    def test_good_resolution(self):
        result = check_resolution(3000, 4000, 3000, 4000)
        assert result["quality"] == "good"

    def test_acceptable_resolution(self):
        result = check_resolution(2000, 2500, 3000, 4000)
        assert result["quality"] == "acceptable"

    def test_low_resolution(self):
        result = check_resolution(500, 600, 3000, 4000)
        assert result["quality"] == "low"
        assert "WARNING" in result["message"]

    def test_coverage_percentage(self):
        result = check_resolution(1500, 2000, 3000, 4000)
        assert result["coverage_pct"] == 50.0


# ── extract_placeholder_size ─────────────────────────────────────────

class TestExtractPlaceholderSize:
    def test_finds_front_placeholder(self):
        variants = [
            {
                "id": 1,
                "placeholders": [
                    {"position": "front", "width": 3153, "height": 3995},
                    {"position": "back", "width": 3153, "height": 3995},
                ],
            }
        ]
        assert extract_placeholder_size(variants, "front") == (3153, 3995)

    def test_returns_none_when_missing(self):
        variants = [{"id": 1, "placeholders": []}]
        assert extract_placeholder_size(variants, "front") is None

    def test_finds_specific_position(self):
        variants = [
            {
                "id": 1,
                "placeholders": [
                    {"position": "back", "width": 2000, "height": 3000},
                ],
            }
        ]
        assert extract_placeholder_size(variants, "back") == (2000, 3000)
        assert extract_placeholder_size(variants, "front") is None
