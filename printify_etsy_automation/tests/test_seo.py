"""Tests for seo.py — Etsy limit enforcement and heuristic generation."""

import sys
import types

import pytest

from printify_etsy_automation.seo import (
    _PRODUCT_CATEGORY_TAGS,
    generate_seo,
    generate_seo_per_product,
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


    def test_filename_used_when_no_path(self):
        meta = _generate_heuristic(
            image_path=None,
            hint="",
            product_types=["sticker"],
            filename="sunset_wolf.png",
        )
        assert meta.title.startswith("Sunset Wolf")
        assert "sunset wolf" in meta.tags

    def test_generate_seo_passes_filename_for_in_memory_image(self):
        meta = generate_seo(
            image_bytes=b"\x89PNG fake", product_types=["mug"],
            filename="sunset_wolf.png",
        )
        assert meta.title.startswith("Sunset Wolf")


MIX = ["tshirt", "mug", "poster"]
LONG_HINT = (
    "retro sunset mountain wolf howling moon forest camping adventure "
    "outdoor hiking nature lover vintage"
)


def _other_category_tags(pt, types=MIX):
    own = {t.lower() for t in _PRODUCT_CATEGORY_TAGS[pt]}
    return {
        t.lower()
        for other in types if other != pt
        for t in _PRODUCT_CATEGORY_TAGS[other]
    } - own


def _assert_limits(meta):
    assert len(meta.title) <= ETSY_TITLE_LIMIT
    assert len(meta.tags) <= ETSY_MAX_TAGS
    assert all(len(t) <= ETSY_TAG_CHAR_LIMIT for t in meta.tags)


class TestPerProductHeuristic:
    def test_each_listing_mentions_only_its_own_product_type(self):
        metas = generate_seo_per_product(
            image_path="/tmp/cool_cat.png", product_types=MIX
        )
        assert list(metas) == MIX
        for pt, meta in metas.items():
            _assert_limits(meta)
            assert meta.title.startswith("Cool Cat")
            tags = [t.lower() for t in meta.tags]
            for own in _PRODUCT_CATEGORY_TAGS[pt]:
                assert own in tags
                assert own.title() in meta.title
            for foreign in _other_category_tags(pt):
                assert foreign not in tags
                assert foreign not in meta.title.lower()
                assert foreign not in meta.description.lower()

    def test_own_category_tags_survive_a_full_tag_list(self):
        metas = generate_seo_per_product(
            image_path="/tmp/x.png", hint=LONG_HINT, product_types=MIX
        )
        for pt, meta in metas.items():
            _assert_limits(meta)
            assert len(meta.tags) == ETSY_MAX_TAGS
            tags = [t.lower() for t in meta.tags]
            for own in _PRODUCT_CATEGORY_TAGS[pt]:
                assert own in tags
            assert not _other_category_tags(pt) & set(tags)
            # design keywords still lead the list
            assert tags[0] == "retro sunset"

    @pytest.mark.parametrize("pt", sorted(_PRODUCT_CATEGORY_TAGS))
    def test_single_product_type_matches_generate_seo(self, pt):
        for hint in ("", "angel number 444 spiritual gift"):
            expected = generate_seo(
                image_path="/tmp/cool_cat.png", hint=hint, product_types=[pt]
            )
            metas = generate_seo_per_product(
                image_path="/tmp/cool_cat.png", hint=hint, product_types=[pt]
            )
            assert list(metas) == [pt]
            assert metas[pt] == expected

    def test_listing_is_the_same_alone_or_with_other_product_types(self):
        for hint in ("", LONG_HINT, "coffee mug lover wall art"):
            together = generate_seo_per_product(
                image_path="/tmp/cool_cat.png", hint=hint, product_types=MIX
            )
            for pt in MIX:
                alone = generate_seo_per_product(
                    image_path="/tmp/cool_cat.png", hint=hint, product_types=[pt]
                )
                assert together[pt] == alone[pt]

    def test_filename_is_passed_through(self):
        metas = generate_seo_per_product(
            image_bytes=b"\x89PNG fake", product_types=["mug", "poster"],
            filename="sunset_wolf.png",
        )
        for meta in metas.values():
            assert meta.title.startswith("Sunset Wolf")

    def test_no_product_types(self):
        assert generate_seo_per_product(image_path="/tmp/a.png") == {}


class _FakeAnthropic:
    """Records every messages.create call; never touches the network."""

    calls: list = []

    def __init__(self, api_key=""):
        self.messages = self

    def create(self, **kwargs):
        type(self).calls.append(kwargs)
        text = (
            '{"title": "Howling Wolf Moon Art", '
            '"tags": ["t1","t2","t3","t4","t5","t6","t7","t8","t9","t10",'
            '"t11","t12","t13"], '
            '"description": "A wolf howling at the moon."}'
        )
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(type="text", text=text)]
        )


@pytest.fixture
def fake_anthropic(monkeypatch):
    _FakeAnthropic.calls = []
    module = types.ModuleType("anthropic")
    module.Anthropic = _FakeAnthropic
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return _FakeAnthropic


def _prompt_text(call):
    return call["messages"][0]["content"][1]["text"]


class TestPerProductClaude:
    def test_claude_is_called_once_for_several_product_types(self, fake_anthropic):
        metas = generate_seo_per_product(
            image_bytes=b"\x89PNG fake", product_types=MIX, api_key="test-key",
            hint="wolf",
        )
        assert len(fake_anthropic.calls) == 1
        prompt = _prompt_text(fake_anthropic.calls[0])
        assert "Designed for" not in prompt
        assert "do not name any product type" in prompt
        assert "wolf" in prompt
        for pt, meta in metas.items():
            _assert_limits(meta)
            assert meta.source == "claude"
            assert meta.title.startswith("Howling Wolf Moon Art")
            assert meta.description == "A wolf howling at the moon."
            tags = [t.lower() for t in meta.tags]
            assert tags[:10] == [f"t{i}" for i in range(1, 11)]
            for own in _PRODUCT_CATEGORY_TAGS[pt]:
                assert own in tags
            for foreign in _other_category_tags(pt):
                assert foreign not in tags
                assert foreign not in meta.title.lower()

    def test_single_product_type_uses_claude_output_unchanged(self, fake_anthropic):
        metas = generate_seo_per_product(
            image_bytes=b"\x89PNG fake", product_types=["mug"], api_key="test-key",
        )
        assert len(fake_anthropic.calls) == 1
        single_prompt = _prompt_text(fake_anthropic.calls[0])
        expected = generate_seo(
            image_bytes=b"\x89PNG fake", product_types=["mug"], api_key="test-key",
        )
        assert _prompt_text(fake_anthropic.calls[1]) == single_prompt
        assert single_prompt == "Designed for: mug.\nReturn JSON only."
        assert metas == {"mug": expected}
        assert metas["mug"].title == "Howling Wolf Moon Art"
        assert len(metas["mug"].tags) == 13

    def test_claude_failure_falls_back_to_per_product_heuristic(
        self, fake_anthropic, monkeypatch
    ):
        def boom(self, **kwargs):
            type(self).calls.append(kwargs)
            raise RuntimeError("api down")

        monkeypatch.setattr(_FakeAnthropic, "create", boom)
        metas = generate_seo_per_product(
            image_path=None, image_bytes=b"\x89PNG fake", product_types=MIX,
            api_key="test-key", filename="cool_cat.png",
        )
        assert len(fake_anthropic.calls) == 1
        assert metas == generate_seo_per_product(
            image_path="/tmp/cool_cat.png", product_types=MIX
        )
