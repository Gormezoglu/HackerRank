"""Tests for seo.py — Etsy limit enforcement and heuristic generation."""

from printify_etsy_automation.seo import (
    _enforce_etsy_limits,
    _generate_heuristic,
    SEOMetadata,
    ETSY_TITLE_LIMIT,
    ETSY_MAX_TAGS,
    ETSY_TAG_CHAR_LIMIT,
    ETSY_DESCRIPTION_LIMIT,
)


class TestEnforceEtsyLimits:
    def test_title_truncation(self):
        meta = SEOMetadata(title="A" * 200)
        result = _enforce_etsy_limits(meta)
        assert len(result.title) <= ETSY_TITLE_LIMIT

    def test_short_title_unchanged(self):
        meta = SEOMetadata(title="Short Title")
        result = _enforce_etsy_limits(meta)
        assert result.title == "Short Title"

    def test_empty_title_gets_default(self):
        meta = SEOMetadata(title="")
        result = _enforce_etsy_limits(meta)
        assert result.title == "Custom Design"

    def test_tags_capped_at_13(self):
        meta = SEOMetadata(title="T", tags=[f"tag{i}" for i in range(20)])
        result = _enforce_etsy_limits(meta)
        assert len(result.tags) <= ETSY_MAX_TAGS

    def test_long_tags_truncated(self):
        meta = SEOMetadata(title="T", tags=["a" * 30])
        result = _enforce_etsy_limits(meta)
        assert len(result.tags[0]) <= ETSY_TAG_CHAR_LIMIT

    def test_tags_stripped_of_special_chars(self):
        meta = SEOMetadata(title="T", tags=["hello, world!", "good@stuff"])
        result = _enforce_etsy_limits(meta)
        for tag in result.tags:
            assert "," not in tag
            assert "@" not in tag

    def test_description_truncation(self):
        meta = SEOMetadata(title="T", description="X" * 1500)
        result = _enforce_etsy_limits(meta)
        assert len(result.description) <= ETSY_DESCRIPTION_LIMIT

    def test_duplicate_tags_removed(self):
        meta = SEOMetadata(title="T", tags=["hello", "Hello", "HELLO", "world"])
        result = _enforce_etsy_limits(meta)
        assert len(result.tags) == 2  # "hello" and "world"


class TestHeuristicGeneration:
    def test_basic_generation(self):
        meta = _generate_heuristic(
            image_path="/tmp/cool_cat.png",
            hint="",
            product_types=["tshirt"],
        )
        assert "Cool Cat" in meta.title
        assert len(meta.tags) > 0
        assert len(meta.description) > 0
        assert meta.source == "heuristic"

    def test_hint_overrides_filename(self):
        meta = _generate_heuristic(
            image_path="/tmp/IMG_12345.png",
            hint="sunset beach vibes",
            product_types=["poster"],
        )
        assert "Sunset Beach Vibes" in meta.title

    def test_multi_product_tags(self):
        meta = _generate_heuristic(
            image_path="/tmp/design.png",
            hint="",
            product_types=["tshirt", "mug", "poster"],
        )
        # Should include tags from all three product categories
        tag_text = " ".join(meta.tags).lower()
        assert "tee" in tag_text or "shirt" in tag_text
        assert "mug" in tag_text
        assert "art" in tag_text or "poster" in tag_text

    def test_no_path_no_hint(self):
        meta = _generate_heuristic(
            image_path=None,
            hint="",
            product_types=["sticker"],
        )
        assert "Design" in meta.title
        assert meta.source == "heuristic"
