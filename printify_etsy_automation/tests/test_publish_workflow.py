"""Tests for publish_design: partial failures and tracking (no live API)."""

import json

import pytest

from printify_etsy_automation import publisher, registry
from printify_etsy_automation.products import PRODUCTS

TYPES = list(PRODUCTS.keys())[:3]


class FakeClient:
    """In-memory stand-in for PrintifyClient."""

    def __init__(self, **failures):
        # failures: step name -> set of 1-based call numbers that raise
        self.failures = {k: set(v) for k, v in failures.items()}
        self.calls = {"variants": 0, "create": 0, "tags": 0, "publish": 0}
        self.created = []      # kwargs of each successful create_product
        self.tag_updates = []  # (product_id, tags)
        self.published = []

    def _maybe_fail(self, step):
        self.calls[step] += 1
        if self.calls[step] in self.failures.get(step, ()):
            raise RuntimeError(f"Printify API error 500: {step} boom")

    def upload_image_from_file(self, path):
        if "upload" in self.failures:
            raise RuntimeError("Printify API error 500: upload boom")
        return {"id": "img1"}

    def upload_image_from_bytes(self, data, filename):
        return {"id": "img1"}

    def get_variants(self, blueprint_id, print_provider_id):
        self._maybe_fail("variants")
        return {
            "variants": [
                {"id": 1, "title": "One / S", "options": {}, "placeholders": []},
            ]
        }

    def create_product(self, **kwargs):
        self._maybe_fail("create")
        self.created.append(kwargs)
        return {"id": f"prod{len(self.created)}", "images": []}

    def update_product(self, product_id, **fields):
        self._maybe_fail("tags")
        self.tag_updates.append((product_id, fields.get("tags")))
        return {}

    def publish_product(self, product_id):
        self._maybe_fail("publish")
        self.published.append(product_id)
        return {"status": "publishing", "product_id": product_id}


@pytest.fixture
def image(tmp_path):
    from PIL import Image

    path = tmp_path / "design.png"
    Image.new("RGBA", (50, 50), (255, 0, 0, 255)).save(path)
    return str(path)


@pytest.fixture
def use_client(monkeypatch):
    def _install(**failures):
        client = FakeClient(**failures)
        monkeypatch.setattr(publisher, "PrintifyClient", lambda **kw: client)
        return client

    return _install


def _publish(image, **kwargs):
    kwargs.setdefault("product_types", TYPES)
    kwargs.setdefault("title", "My Title")
    return publisher.publish_design(image_path=image, **kwargs)


# ── Fix A: partial failures ──────────────────────────────────────────

class TestPartialFailure:
    def test_create_error_keeps_other_results(self, image, use_client):
        client = use_client(create={2})
        results = _publish(image)

        assert [r["product_type"] for r in results] == TYPES
        assert [r["status"] for r in results] == ["publishing", "error", "publishing"]
        assert results[0]["product_id"] == "prod1"
        assert "product_id" not in results[1]
        assert "create boom" in results[1]["message"]
        assert results[1]["step"] == "create"
        assert results[2]["product_id"] == "prod2"
        assert client.published == ["prod1", "prod2"]

    def test_variant_fetch_error_keeps_other_results(self, image, use_client):
        use_client(variants={1})
        results = _publish(image)
        assert [r["status"] for r in results] == ["error", "publishing", "publishing"]
        assert results[0]["step"] == "variants"
        assert "variants boom" in results[0]["message"]

    def test_tag_update_error_reports_product_id_and_does_not_publish(
        self, image, use_client
    ):
        client = use_client(tags={1})
        results = _publish(image)
        assert [r["status"] for r in results] == ["error", "publishing", "publishing"]
        assert results[0]["product_id"] == "prod1"
        assert results[0]["step"] == "tags"
        assert "tags boom" in results[0]["message"]
        assert "prod1" not in client.published

    def test_publish_error_reports_product_id(self, image, use_client):
        use_client(publish={3})
        results = _publish(image)
        assert [r["status"] for r in results] == ["publishing", "publishing", "error"]
        assert results[2]["product_id"] == "prod3"
        assert results[2]["step"] == "publish"
        assert "publish boom" in results[2]["message"]

    def test_ab_variant_failure_is_independent(self, image, use_client):
        use_client(create={1})
        results = _publish(
            image, product_types=TYPES[:1], use_seo=True, ab_titles=2,
            description="d", tags=["x"],
        )
        assert [r["status"] for r in results] == ["error", "publishing"]
        assert [r["ab_variant"] for r in results] == ["A", "B"]

    def test_upload_failure_still_raises(self, image, use_client):
        use_client(upload={1})
        with pytest.raises(RuntimeError):
            _publish(image)

    def test_unknown_product_type_still_raises(self, image, use_client):
        use_client()
        with pytest.raises(ValueError):
            _publish(image, product_types=["nope"])

    def test_registry_failure_does_not_lose_result(
        self, image, use_client, tmp_path
    ):
        use_client()
        bad = tmp_path / "bad_registry.json"
        bad.write_text("{corrupt", encoding="utf-8")
        results = _publish(image, product_types=TYPES[:1], registry_path=str(bad))
        assert results[0]["status"] == "publishing"
        assert results[0]["product_id"] == "prod1"
        assert "tracking_warning" in results[0]
        assert bad.read_text(encoding="utf-8") == "{corrupt"


# ── Finishing a product whose tag/publish step failed ────────────────

class TestFinishProduct:
    def test_failed_results_carry_the_tags_meant_to_be_set(
        self, image, use_client
    ):
        client = use_client(tags={1}, publish={2})
        results = _publish(image, tags=["one", "two"])
        assert [r.get("step") for r in results] == ["tags", None, "publish"]
        # exactly what the tag update sent / would have sent
        assert results[2]["tags"] == client.tag_updates[1][1]
        assert results[0]["tags"][:2] == ["one", "two"]
        assert len(results[0]["tags"]) > 2  # merged with product defaults
        assert "tags" not in results[1]

    def test_tags_step_sets_tags_and_stays_draft(self, use_client):
        client = use_client()
        result = publisher.finish_product("p1", "tags", tags=["a", "b"])
        assert result == {"product_id": "p1", "status": "created"}
        assert client.tag_updates == [("p1", ["a", "b"])]
        assert client.published == [] and client.created == []

    def test_tags_step_then_publishes_when_asked(self, use_client):
        client = use_client()
        result = publisher.finish_product(
            "p1", "tags", tags=["a"], auto_publish=True
        )
        assert result["status"] == "publishing"
        assert client.tag_updates == [("p1", ["a"])]
        assert client.published == ["p1"]

    def test_publish_step_only_publishes(self, use_client):
        client = use_client()
        result = publisher.finish_product(
            "p1", "publish", tags=["a"], auto_publish=True
        )
        assert result["status"] == "publishing"
        assert client.tag_updates == [] and client.published == ["p1"]

    def test_publish_step_without_publish_calls_nothing(self, use_client):
        client = use_client()
        result = publisher.finish_product("p1", "publish")
        assert result == {"product_id": "p1", "status": "created"}
        assert client.calls == {
            "variants": 0, "create": 0, "tags": 0, "publish": 0,
        }

    def test_tag_failure_does_not_publish(self, use_client):
        client = use_client(tags={1})
        result = publisher.finish_product(
            "p1", "tags", tags=["a"], auto_publish=True
        )
        assert result["status"] == "error" and result["step"] == "tags"
        assert "tags boom" in result["message"]
        assert client.published == []

    def test_publish_failure_after_tags_reports_publish_step(self, use_client):
        client = use_client(publish={1})
        result = publisher.finish_product(
            "p1", "tags", tags=["a"], auto_publish=True
        )
        assert result["status"] == "error" and result["step"] == "publish"
        assert "publish boom" in result["message"]
        assert client.tag_updates == [("p1", ["a"])]

    def test_tags_step_without_tags_is_an_error_not_a_guess(self, use_client):
        client = use_client()
        result = publisher.finish_product("p1", "tags", auto_publish=True)
        assert result["status"] == "error" and result["step"] == "tags"
        assert client.tag_updates == [] and client.published == []

    def test_batch_finishes_what_publish_design_left_incomplete(
        self, image, use_client, tmp_path, monkeypatch
    ):
        # Real publish_design + finish_product behind batch_publish.
        from pathlib import Path

        from printify_etsy_automation import batch

        folder = Path(image).parent / "designs"
        folder.mkdir()
        Path(image).rename(folder / "design.png")
        client = use_client(tags={1})

        first = batch.batch_publish(
            str(folder), product_types=TYPES[:1], auto_publish=True,
            rate_limit_sec=0,
        )
        assert [f["file"] for f in first["failed"]] == ["design.png"]
        sent = client.created[0]["tags"]
        assert sent

        second = batch.batch_publish(
            str(folder), product_types=TYPES[:1], auto_publish=True,
            rate_limit_sec=0,
        )
        assert second["processed"] == ["design.png"]
        assert len(client.created) == 1  # never a second product
        assert client.tag_updates == [("prod1", sent)]
        assert client.published == ["prod1"]
        manifest = batch.load_manifest(folder / batch.MANIFEST_NAME)
        assert manifest["processed"]["design.png"]["products"][TYPES[0]] == {
            "status": "done", "product_ids": ["prod1"],
        }


# ── Fix C: tracking via registry, not tags/titles ────────────────────

class TestTracking:
    def test_no_meta_tags_and_no_label_in_title(self, image, use_client):
        client = use_client()
        results = _publish(
            image, product_types=TYPES[:2], collection="Angel Numbers",
            use_seo=True, ab_titles=2, description="d", tags=["x"],
        )
        assert len(results) == 4
        sent_tags = [c["tags"] for c in client.created] + [
            tags for _, tags in client.tag_updates
        ]
        for tags in sent_tags:
            assert len(tags) <= 13
            assert not any(t.startswith(("collection:", "ab:")) for t in tags)
        for created in client.created:
            assert "[A]" not in created["title"]
            assert "[B]" not in created["title"]
            assert len(created["title"]) <= 140
        assert [r["title"] for r in results] == [c["title"] for c in client.created]
        assert [r["ab_variant"] for r in results] == ["A", "B", "A", "B"]

    def test_registry_records_collection_and_ab(
        self, image, use_client, _isolated_tracking_registry
    ):
        use_client()
        results = _publish(
            image, product_types=TYPES[:2], collection="Angel Numbers",
            use_seo=True, ab_titles=2, description="d", tags=["x"],
            created_at="2026-05-01T00:00:00+00:00",
        )
        reg = registry.load_registry(_isolated_tracking_registry)
        assert set(reg) == {"prod1", "prod2", "prod3", "prod4"}
        for r in results:
            rec = reg[r["product_id"]]
            assert rec["collection"] == "Angel Numbers"
            assert rec["ab_label"] == r["ab_variant"]
            assert rec["ab_experiment"] == r["ab_experiment"]
            assert rec["product_type"] == r["product_type"]
            assert rec["source_image"] == "design.png"
            assert rec["created_at"] == "2026-05-01T00:00:00+00:00"
        # Variants of one design + product type share an experiment id;
        # different product types do not.
        assert reg["prod1"]["ab_experiment"] == reg["prod2"]["ab_experiment"] != ""
        assert reg["prod3"]["ab_experiment"] == reg["prod4"]["ab_experiment"] != ""
        assert reg["prod1"]["ab_experiment"] != reg["prod3"]["ab_experiment"]

    def test_registry_keeps_entries_across_calls_and_explicit_path(
        self, image, use_client, tmp_path
    ):
        path = tmp_path / "custom_registry.json"
        registry.record_product("old", collection="Old", path=path)
        use_client()
        _publish(image, product_types=TYPES[:1], collection="New",
                 registry_path=str(path))
        reg = registry.load_registry(path)
        assert reg["old"]["collection"] == "Old"
        assert reg["prod1"]["collection"] == "New"
        assert reg["prod1"]["ab_label"] == ""
        assert reg["prod1"]["ab_experiment"] == ""
        assert reg["prod1"]["created_at"]

    def test_product_is_tracked_even_if_publish_fails(
        self, image, use_client, _isolated_tracking_registry
    ):
        use_client(publish={1})
        _publish(image, product_types=TYPES[:1], collection="C")
        reg = registry.load_registry(_isolated_tracking_registry)
        assert reg["prod1"]["collection"] == "C"


# ── Fix D: SEO text per product type ─────────────────────────────────

SEO_TYPES = ["tshirt", "mug", "poster"]
OWN_WORDS = {
    "tshirt": ("Graphic Tee", "graphic tee"),
    "mug": ("Coffee Mug", "coffee mug"),
    "poster": ("Wall Art Print", "wall art print"),
}


@pytest.fixture
def wolf_image(tmp_path):
    from PIL import Image

    path = tmp_path / "sunset_wolf.png"
    Image.new("RGBA", (50, 50), (255, 0, 0, 255)).save(path)
    return path


class TestSeoPerProduct:
    def _check(self, client, results):
        assert [r["product_type"] for r in results] == SEO_TYPES
        assert [pid for pid, _ in client.tag_updates] == [
            r["product_id"] for r in results
        ]
        for pt, created, (_, tags), result in zip(
            SEO_TYPES, client.created, client.tag_updates, results
        ):
            title_word, tag = OWN_WORDS[pt]
            assert created["title"].startswith("Sunset Wolf")
            assert title_word in created["title"]
            assert len(created["title"]) <= 140
            assert tag in tags
            assert created["tags"] == tags
            assert len(tags) <= 13 and all(len(t) <= 20 for t in tags)
            for other in SEO_TYPES:
                if other == pt:
                    continue
                other_title, other_tag = OWN_WORDS[other]
                assert other_title not in created["title"]
                assert other_tag not in tags
                assert other_title not in created["description"]
            assert result["title"] == created["title"]
            assert result["seo"]["title"] == created["title"]

    def test_each_listing_gets_only_its_own_keywords(self, wolf_image, use_client):
        client = use_client()
        results = publisher.publish_design(
            image_path=str(wolf_image), product_types=SEO_TYPES, use_seo=True
        )
        self._check(client, results)

    def test_design_seo_is_generated_once(self, wolf_image, use_client, monkeypatch):
        use_client()
        calls = []
        real = publisher.generate_seo_per_product
        monkeypatch.setattr(
            publisher, "generate_seo_per_product",
            lambda **kw: calls.append(kw) or real(**kw),
        )
        publisher.publish_design(
            image_path=str(wolf_image), product_types=SEO_TYPES, use_seo=True
        )
        assert len(calls) == 1
        assert calls[0]["product_types"] == SEO_TYPES

    def test_web_upload_bytes_use_original_filename(self, wolf_image, use_client):
        client = use_client()
        results = publisher.publish_design(
            image_bytes=(wolf_image.read_bytes(), "sunset_wolf.png"),
            product_types=SEO_TYPES, use_seo=True,
        )
        self._check(client, results)

    def test_preprocessed_image_uses_original_filename(
        self, wolf_image, use_client, monkeypatch
    ):
        client = use_client()
        monkeypatch.setattr(
            publisher, "preprocess_image",
            lambda **kw: (wolf_image.read_bytes(), "processed.png"),
        )
        results = publisher.publish_design(
            image_path=str(wolf_image), product_types=SEO_TYPES, use_seo=True,
            auto_crop=True,
        )
        self._check(client, results)

    def test_explicit_title_and_tags_still_win(self, wolf_image, use_client):
        client = use_client()
        publisher.publish_design(
            image_path=str(wolf_image), product_types=SEO_TYPES, use_seo=True,
            title="My Title", tags=["mine"],
        )
        assert [c["title"] for c in client.created] == ["My Title"] * 3
        assert all(c["tags"][0] == "mine" for c in client.created)
        # the description is the only generated part
        assert all("Sunset Wolf" in c["description"] for c in client.created)

    def test_ab_titles_are_built_from_each_products_own_title(
        self, wolf_image, use_client
    ):
        client = use_client()
        results = publisher.publish_design(
            image_path=str(wolf_image), product_types=["mug", "poster"],
            use_seo=True, ab_titles=2,
        )
        assert [r["ab_variant"] for r in results] == ["A", "B", "A", "B"]
        titles = [c["title"] for c in client.created]
        assert all("Coffee Mug" in t and "Wall Art" not in t for t in titles[:2])
        assert all("Wall Art Print" in t and "Mug" not in t for t in titles[2:])

    def test_ab_titles_generated_once_for_a_shared_title(
        self, wolf_image, use_client, monkeypatch
    ):
        use_client()
        calls = []
        real = publisher._generate_ab_titles
        monkeypatch.setattr(
            publisher, "_generate_ab_titles",
            lambda **kw: calls.append(kw) or real(**kw),
        )
        publisher.publish_design(
            image_path=str(wolf_image), product_types=SEO_TYPES, use_seo=True,
            ab_titles=2, title="My Title",
        )
        assert len(calls) == 1
