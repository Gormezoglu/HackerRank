"""Tests for publisher.py — tag merging logic."""

from printify_etsy_automation.publisher import _merge_tags
from printify_etsy_automation.seo import ETSY_MAX_TAGS


class TestMergeTags:
    def test_none_sources(self):
        result = _merge_tags(None, None)
        assert result == []

    def test_single_source_under_limit(self):
        tags = ["a", "b", "c"]
        result = _merge_tags(tags)
        assert result == ["a", "b", "c"]

    def test_fills_to_limit(self):
        source1 = ["tag1", "tag2"]
        source2 = [f"fill{i}" for i in range(20)]
        result = _merge_tags(source1, source2)
        assert len(result) == ETSY_MAX_TAGS
        assert result[0] == "tag1"
        assert result[1] == "tag2"

    def test_deduplication_case_insensitive(self):
        source1 = ["Graphic Tee", "custom"]
        source2 = ["graphic tee", "CUSTOM", "new tag"]
        result = _merge_tags(source1, source2)
        assert result == ["Graphic Tee", "custom", "new tag"]

    def test_priority_order(self):
        """First source wins over second."""
        seo = ["seo1", "seo2"]
        defaults = ["default1", "default2"]
        result = _merge_tags(seo, defaults)
        assert result[:2] == ["seo1", "seo2"]
        assert result[2:4] == ["default1", "default2"]

    def test_strips_whitespace(self):
        result = _merge_tags(["  hello ", " world  "])
        assert result == ["hello", "world"]

    def test_skips_empty_strings(self):
        result = _merge_tags(["a", "", "  ", "b"])
        assert result == ["a", "b"]

    def test_cap_at_13(self):
        tags = [f"tag{i}" for i in range(20)]
        result = _merge_tags(tags)
        assert len(result) == 13

    def test_custom_limit(self):
        tags = [f"tag{i}" for i in range(20)]
        result = _merge_tags(tags, limit=5)
        assert len(result) == 5
