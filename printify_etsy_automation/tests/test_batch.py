"""Tests for batch.py — resume manifest behaviour (no live API)."""

import json
import os
from pathlib import Path

import pytest

from printify_etsy_automation import batch, publisher
from printify_etsy_automation.seo import SEOMetadata

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakePublisher:
    """Stand-in for publish_design; fails for configured product types."""

    def __init__(self):
        self.calls = []          # (image name, product_types)
        self.fail_create = set()  # product types that fail before creation
        self.fail_publish = set()  # product types created, then failing
        self.fail_tags = set()    # product types created, tag update failing
        self.raise_for = set()    # image names that raise outright
        self._n = 0

    def __call__(self, image_path, product_types, **kwargs):
        name = Path(image_path).name
        self.calls.append((name, list(product_types)))
        if name in self.raise_for:
            raise RuntimeError("upload boom")
        results = []
        for pt in product_types:
            if pt in self.fail_create:
                results.append({
                    "product_type": pt, "status": "error",
                    "step": "create", "message": "create boom",
                })
                continue
            self._n += 1
            pid = f"prod{self._n}"
            if pt in self.fail_tags:
                results.append({
                    "product_type": pt, "status": "error", "step": "tags",
                    "product_id": pid, "message": "tags boom",
                    "tags": [f"{pt}-tag-1", f"{pt}-tag-2"],
                })
                continue
            if pt in self.fail_publish:
                results.append({
                    "product_type": pt, "status": "error", "step": "publish",
                    "product_id": pid, "message": "publish boom",
                })
                continue
            results.append({
                "product_type": pt, "status": "created", "product_id": pid,
                "title": "t", "mockups": [],
            })
        return results


@pytest.fixture
def fake(monkeypatch):
    pub = FakePublisher()
    monkeypatch.setattr(batch, "publish_design", pub)
    monkeypatch.setattr(
        batch, "generate_seo_per_product",
        lambda **kw: {
            pt: SEOMetadata(
                title="T", tags=["a"], description="d", source="heuristic"
            )
            for pt in kw["product_types"]
        },
    )
    return pub


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "designs"
    d.mkdir()
    for name in ("a.png", "b.png"):
        (d / name).write_bytes(b"not a real png")
    return d


def run(folder, **kwargs):
    kwargs.setdefault("rate_limit_sec", 0)
    return batch.batch_publish(str(folder), **kwargs)


def manifest_of(folder):
    return json.loads((folder / batch.MANIFEST_NAME).read_text(encoding="utf-8"))


# ── (1) dry run never touches the manifest ───────────────────────────

class TestDryRun:
    def test_dry_run_does_not_create_manifest(self, folder, fake):
        run(folder, dry_run=True)
        assert not (folder / batch.MANIFEST_NAME).exists()
        assert fake.calls == []

    def test_dry_run_previews_seo_per_product_type(
        self, folder, monkeypatch, capsys
    ):
        # Real (heuristic) SEO: the preview must show what a real run uses,
        # i.e. one title/tag set per product type, not one mixed set.
        monkeypatch.setattr(batch, "publish_design", FakePublisher())
        run(folder, product_types=["tshirt", "poster"], dry_run=True)
        out = capsys.readouterr().out
        titles = [
            line.split("title:", 1)[1].strip()
            for line in out.splitlines() if "title:" in line
        ]
        assert len(titles) == 4  # 2 images x 2 product types
        tee, poster = titles[0], titles[1]
        assert "Graphic Tee" in tee and "Wall Art Print" not in tee
        assert "Wall Art Print" in poster and "Graphic Tee" not in poster
        assert "SEO for tshirt" in out and "SEO for poster" in out

    def test_real_run_after_dry_run_processes_every_image(self, folder, fake):
        run(folder, dry_run=True)
        summary = run(folder)
        assert summary["processed"] == ["a.png", "b.png"]
        assert summary["skipped"] == []
        assert [c[0] for c in fake.calls] == ["a.png", "b.png"]

    def test_dry_run_does_not_alter_existing_manifest(self, folder, fake):
        fake.fail_create = {"mug"}
        run(folder, product_types=["tshirt", "mug"])
        path = folder / batch.MANIFEST_NAME
        before = path.read_bytes()
        run(folder, product_types=["tshirt", "mug"], dry_run=True)
        run(folder, product_types=["tshirt", "mug"], dry_run=True, force=True)
        assert path.read_bytes() == before

    def test_old_dry_run_entries_do_not_block_real_run(self, folder, fake):
        # Manifests polluted by the old dry-run behaviour must not skip.
        (folder / batch.MANIFEST_NAME).write_text(json.dumps({"processed": {
            "a.png": {
                "timestamp": 1.0, "product_ids": [], "hint": "",
                "results": [{"product_type": "tshirt", "status": "dry-run"}],
            }
        }}), encoding="utf-8")
        summary = run(folder)
        assert summary["processed"] == ["a.png", "b.png"]


# ── (2) per-product-type resume ──────────────────────────────────────

class TestPartialResume:
    def test_partial_failure_is_recorded_per_product_type(self, folder, fake):
        fake.fail_create = {"mug"}
        summary = run(folder, product_types=["tshirt", "mug"])

        assert summary["processed"] == []
        assert [f["file"] for f in summary["failed"]] == ["a.png", "b.png"]
        assert "mug" in summary["failed"][0]["error"]

        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["tshirt"] == {
            "status": "done", "product_ids": ["prod1"],
        }
        assert entry["products"]["mug"]["status"] == "failed"
        assert entry["products"]["mug"]["product_ids"] == []
        assert "create boom" in entry["products"]["mug"]["error"]
        assert entry["product_ids"] == ["prod1"]

    def test_rerun_creates_only_missing_product_types(self, folder, fake):
        fake.fail_create = {"mug"}
        run(folder, product_types=["tshirt", "mug"])
        fake.calls.clear()
        fake.fail_create = set()

        summary = run(folder, product_types=["tshirt", "mug"])

        assert fake.calls == [("a.png", ["mug"]), ("b.png", ["mug"])]
        assert summary["processed"] == ["a.png", "b.png"]
        assert summary["failed"] == []
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["tshirt"]["product_ids"] == ["prod1"]
        assert entry["products"]["mug"]["status"] == "done"
        assert entry["product_ids"] == ["prod1", entry["products"]["mug"]["product_ids"][0]]
        # one result row per product type, no stale error row
        assert sorted(r["product_type"] for r in entry["results"]) == ["mug", "tshirt"]
        assert all(r["status"] == "created" for r in entry["results"])

        fake.calls.clear()
        summary = run(folder, product_types=["tshirt", "mug"])
        assert fake.calls == []
        assert summary["skipped"] == ["a.png", "b.png"]

    def test_new_product_type_is_added_to_done_image(self, folder, fake):
        run(folder, product_types=["tshirt"])
        fake.calls.clear()
        run(folder, product_types=["tshirt", "mug"])
        assert fake.calls == [("a.png", ["mug"]), ("b.png", ["mug"])]

    def test_created_but_unpublished_product_is_not_recreated(
        self, folder, fake, client
    ):
        fake.fail_publish = {"mug"}
        run(folder, product_types=["tshirt", "mug"])
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"]["status"] == "incomplete"
        mug_id = entry["products"]["mug"]["product_ids"][0]
        assert mug_id in entry["product_ids"]

        fake.calls.clear()
        fake.fail_publish = set()
        summary = run(folder, product_types=["tshirt", "mug"])

        assert fake.calls == []  # no duplicate product
        # Tags were set and this run has no --publish: done, as a draft.
        assert client.log == []
        assert summary["processed"] == ["a.png", "b.png"]
        assert summary["failed"] == [] and summary["skipped"] == []
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"] == {
            "status": "done", "product_ids": [mug_id],
        }

    def test_exception_keeps_existing_entry(self, folder, fake):
        fake.fail_create = {"mug"}
        run(folder, product_types=["tshirt", "mug"])
        before = manifest_of(folder)["processed"]["a.png"]

        fake.raise_for = {"a.png"}
        summary = run(folder, product_types=["tshirt", "mug"])
        assert "a.png" in [f["file"] for f in summary["failed"]]
        assert manifest_of(folder)["processed"]["a.png"] == before

    def test_force_failure_keeps_other_images_records(self, folder, fake):
        run(folder)
        before = manifest_of(folder)["processed"]
        fake.raise_for = {"a.png", "b.png"}
        run(folder, force=True)
        assert manifest_of(folder)["processed"] == before

    def test_force_reprocesses(self, folder, fake):
        run(folder)
        fake.calls.clear()
        run(folder, force=True)
        assert fake.calls == [("a.png", ["tshirt"]), ("b.png", ["tshirt"])]


# ── (2b) finishing incomplete products on a later run ────────────────

class FakeFinishClient:
    """Stand-in for PrintifyClient: only the calls finishing may make."""

    def __init__(self):
        self.log = []               # ("tags", id, tags) / ("publish", id)
        self.fail_tags = set()      # product ids whose tag update raises
        self.fail_publish = set()   # product ids whose publish raises

    def update_product(self, product_id, **fields):
        if product_id in self.fail_tags:
            raise RuntimeError("tags boom again")
        assert list(fields) == ["tags"]
        self.log.append(("tags", product_id, fields["tags"]))
        return {}

    def publish_product(self, product_id):
        if product_id in self.fail_publish:
            raise RuntimeError("publish boom again")
        self.log.append(("publish", product_id))
        return {"status": "publishing", "product_id": product_id}

    def __getattr__(self, name):  # create/upload/...: finishing must not
        raise AssertionError(f"unexpected client call: {name}")


@pytest.fixture
def client(monkeypatch):
    c = FakeFinishClient()
    monkeypatch.setattr(publisher, "PrintifyClient", lambda **kw: c)
    return c


MUG_TAGS = ["mug-tag-1", "mug-tag-2"]


class TestFinishIncomplete:
    TYPES = ["tshirt", "mug"]

    def _first_run(self, folder, fake, step, **kwargs):
        """tshirt done, mug created (prod2 / prod4) but failing at step."""
        setattr(fake, f"fail_{step}", {"mug"})
        run(folder, product_types=self.TYPES, **kwargs)
        setattr(fake, f"fail_{step}", set())
        fake.calls.clear()

    def test_manifest_records_step_tags_and_product_id(self, folder, fake):
        self._first_run(folder, fake, "tags")
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug["status"] == "incomplete"
        assert mug["product_ids"] == ["prod2"]
        assert mug["pending"] == [{
            "product_id": "prod2", "step": "tags", "tags": MUG_TAGS,
            "error": "tags boom",
        }]

    def test_manifest_records_publish_step(self, folder, fake):
        self._first_run(folder, fake, "publish", auto_publish=True)
        mug = manifest_of(folder)["processed"]["b.png"]["products"]["mug"]
        assert mug["pending"] == [{
            "product_id": "prod4", "step": "publish", "tags": None,
            "error": "publish boom",
        }]

    def test_tag_failure_is_finished_as_draft_without_publish(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "tags")
        summary = run(folder, product_types=self.TYPES)

        assert fake.calls == []  # nothing created again
        assert client.log == [
            ("tags", "prod2", MUG_TAGS), ("tags", "prod4", MUG_TAGS),
        ]
        assert summary["processed"] == ["a.png", "b.png"]
        assert summary["failed"] == [] and summary["incomplete"] == []
        assert [(f["file"], f["product_type"], f["product_id"])
                for f in summary["finished"]] == [
            ("a.png", "mug", "prod2"), ("b.png", "mug", "prod4"),
        ]
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"] == {
            "status": "done", "product_ids": ["prod2"],
        }
        assert entry["product_ids"] == ["prod1", "prod2"]
        # the stale error row is replaced by the finished state
        row = [r for r in entry["results"] if r["product_type"] == "mug"]
        assert row == [
            {"product_type": "mug", "status": "created", "product_id": "prod2"}
        ]

        # a third run has nothing left to do
        client.log.clear()
        summary = run(folder, product_types=self.TYPES, auto_publish=True)
        assert client.log == [] and fake.calls == []
        assert summary["skipped"] == ["a.png", "b.png"]

    def test_tag_failure_is_tagged_then_published_with_publish(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "tags", auto_publish=True)
        summary = run(folder, product_types=self.TYPES, auto_publish=True)

        assert fake.calls == []
        assert client.log == [
            ("tags", "prod2", MUG_TAGS), ("publish", "prod2"),
            ("tags", "prod4", MUG_TAGS), ("publish", "prod4"),
        ]
        assert summary["processed"] == ["a.png", "b.png"]
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"] == {
            "status": "done", "product_ids": ["prod2"],
        }
        row = [r for r in entry["results"] if r["product_type"] == "mug"]
        assert row[0]["status"] == "publishing"

    def test_publish_failure_is_published_only_when_asked(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "publish", auto_publish=True)
        summary = run(folder, product_types=self.TYPES, auto_publish=True)

        assert fake.calls == []
        assert client.log == [("publish", "prod2"), ("publish", "prod4")]
        assert summary["processed"] == ["a.png", "b.png"]
        mug = manifest_of(folder)["processed"]["b.png"]["products"]["mug"]
        assert mug == {"status": "done", "product_ids": ["prod4"]}

    def test_publish_failure_without_publish_is_a_done_draft(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "publish", auto_publish=True)
        summary = run(folder, product_types=self.TYPES)  # no --publish

        assert fake.calls == [] and client.log == []
        assert summary["processed"] == ["a.png", "b.png"]
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug == {"status": "done", "product_ids": ["prod2"]}

    def test_failing_again_stays_incomplete_with_same_data(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "tags")
        client.fail_tags = {"prod2"}
        summary = run(folder, product_types=self.TYPES)

        assert fake.calls == []
        assert client.log == [("tags", "prod4", MUG_TAGS)]
        assert summary["processed"] == ["b.png"]
        assert [f["file"] for f in summary["failed"]] == ["a.png"]
        assert "prod2" in summary["failed"][0]["error"]
        assert [(f["file"], f["product_id"]) for f in summary["incomplete"]] == [
            ("a.png", "prod2"),
        ]
        entry = manifest_of(folder)["processed"]["a.png"]
        mug = entry["products"]["mug"]
        assert mug["status"] == "incomplete"
        assert mug["product_ids"] == ["prod2"]
        assert "tags boom again" in mug["error"]
        assert len(mug["pending"]) == 1
        item = mug["pending"][0]
        assert (item["product_id"], item["step"], item["tags"]) == (
            "prod2", "tags", MUG_TAGS,
        )
        assert "tags boom again" in item["error"]
        assert entry["product_ids"] == ["prod1", "prod2"]

        # the next run tries again, and now succeeds
        client.fail_tags = set()
        client.log.clear()
        summary = run(folder, product_types=self.TYPES)
        assert fake.calls == []
        assert client.log == [("tags", "prod2", MUG_TAGS)]
        assert summary["processed"] == ["a.png"]
        assert summary["skipped"] == ["b.png"]
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug == {"status": "done", "product_ids": ["prod2"]}

    def test_tags_set_but_publish_fails_only_publishes_next_time(
        self, folder, fake, client
    ):
        self._first_run(folder, fake, "tags", auto_publish=True)
        client.fail_publish = {"prod2"}
        run(folder, product_types=self.TYPES, auto_publish=True)

        item = manifest_of(folder)["processed"]["a.png"]["products"]["mug"][
            "pending"][0]
        assert item["step"] == "publish"  # tags went through this time
        assert item["tags"] == MUG_TAGS and item["product_id"] == "prod2"
        assert "publish boom again" in item["error"]

        client.fail_publish = set()
        client.log.clear()
        summary = run(folder, product_types=self.TYPES, auto_publish=True)
        assert client.log == [("publish", "prod2")]
        assert summary["processed"] == ["a.png"]
        assert fake.calls == []

    def test_ab_products_are_tracked_and_finished_per_product(
        self, folder, client, monkeypatch
    ):
        # Three A/B products of one type: one fine, two failing differently.
        def ab_publisher(image_path, product_types, **kw):
            return [
                {"product_type": "mug", "status": "publishing",
                 "product_id": "pA", "ab_variant": "A"},
                {"product_type": "mug", "status": "error", "step": "tags",
                 "product_id": "pB", "ab_variant": "B", "message": "tags boom",
                 "tags": ["x", "y"]},
                {"product_type": "mug", "status": "error", "step": "publish",
                 "product_id": "pC", "ab_variant": "C",
                 "message": "publish boom", "tags": ["x", "y"]},
            ]

        (folder / "b.png").unlink()
        monkeypatch.setattr(batch, "publish_design", ab_publisher)
        run(folder, product_types=["mug"], auto_publish=True)
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug["product_ids"] == ["pA", "pB", "pC"]
        assert [(p["product_id"], p["step"]) for p in mug["pending"]] == [
            ("pB", "tags"), ("pC", "publish"),
        ]

        def no_create(*a, **kw):
            raise AssertionError("must not create a second product")

        monkeypatch.setattr(batch, "publish_design", no_create)
        client.fail_publish = {"pC"}
        summary = run(folder, product_types=["mug"], auto_publish=True)

        assert client.log == [("tags", "pB", ["x", "y"]), ("publish", "pB")]
        assert [f["product_id"] for f in summary["finished"]] == ["pB"]
        assert [f["product_id"] for f in summary["incomplete"]] == ["pC"]
        assert [f["file"] for f in summary["failed"]] == ["a.png"]
        entry = manifest_of(folder)["processed"]["a.png"]
        mug = entry["products"]["mug"]
        assert mug["status"] == "incomplete"
        assert mug["product_ids"] == ["pA", "pB", "pC"]
        assert [p["product_id"] for p in mug["pending"]] == ["pC"]
        assert [r["status"] for r in entry["results"]] == [
            "publishing", "publishing", "error",
        ]

        client.fail_publish = set()
        client.log.clear()
        summary = run(folder, product_types=["mug"], auto_publish=True)
        assert client.log == [("publish", "pC")]
        assert summary["processed"] == ["a.png"]
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug == {"status": "done", "product_ids": ["pA", "pB", "pC"]}

    def test_never_created_variant_keeps_type_from_being_marked_done(
        self, folder, client, monkeypatch
    ):
        def ab_publisher(image_path, product_types, **kw):
            return [
                {"product_type": "mug", "status": "error", "step": "create",
                 "ab_variant": "A", "message": "create boom"},
                {"product_type": "mug", "status": "error", "step": "tags",
                 "product_id": "pB", "ab_variant": "B", "message": "tags boom",
                 "tags": ["x"]},
            ]

        (folder / "b.png").unlink()
        monkeypatch.setattr(batch, "publish_design", ab_publisher)
        run(folder, product_types=["mug"])

        def no_create(*a, **kw):
            raise AssertionError("must not create a second product")

        monkeypatch.setattr(batch, "publish_design", no_create)
        run(folder, product_types=["mug"])

        assert client.log == [("tags", "pB", ["x"])]
        mug = manifest_of(folder)["processed"]["a.png"]["products"]["mug"]
        assert mug["status"] == "incomplete"
        assert mug["product_ids"] == ["pB"]
        assert "create boom" in mug["error"]

    def test_finishes_incomplete_and_creates_missing_in_one_run(
        self, folder, fake, client
    ):
        fake.fail_tags = {"mug"}
        fake.fail_create = {"poster"}
        run(folder, product_types=["mug", "poster"])
        fake.fail_tags, fake.fail_create = set(), set()
        fake.calls.clear()

        summary = run(folder, product_types=["mug", "poster"])

        assert fake.calls == [("a.png", ["poster"]), ("b.png", ["poster"])]
        assert [c[1] for c in client.log] == ["prod1", "prod2"]
        assert summary["processed"] == ["a.png", "b.png"]
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"] == {
            "status": "done", "product_ids": ["prod1"],
        }
        assert entry["products"]["poster"]["status"] == "done"
        assert sorted(r["status"] for r in entry["results"]) == [
            "created", "created",
        ]

    def test_finish_is_saved_even_if_creation_then_raises(
        self, folder, fake, client
    ):
        fake.fail_tags = {"mug"}
        fake.fail_create = {"poster"}
        run(folder, product_types=["mug", "poster"])
        fake.fail_tags, fake.fail_create = set(), set()
        fake.raise_for = {"a.png"}

        run(folder, product_types=["mug", "poster"])

        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"]["status"] == "done"
        assert entry["products"]["poster"]["status"] == "failed"

    def test_dry_run_finishes_nothing_and_says_what_it_would_do(
        self, folder, fake, client, capsys
    ):
        self._first_run(folder, fake, "tags")
        path = folder / batch.MANIFEST_NAME
        before = path.read_bytes()
        capsys.readouterr()

        summary = run(
            folder, product_types=self.TYPES, dry_run=True, auto_publish=True
        )

        assert client.log == [] and fake.calls == []
        assert path.read_bytes() == before
        assert summary["finished"] == []
        assert [(f["file"], f["product_id"]) for f in summary["would_finish"]] == [
            ("a.png", "prod2"), ("b.png", "prod4"),
        ]
        out = capsys.readouterr().out
        assert "[dry-run] would finish mug product prod2: set tags and publish" in out
        assert "Would finish: 2" in out
        assert "FINISHED" not in out

    def test_force_recreates_instead_of_finishing(self, folder, fake, client):
        # --force keeps its meaning: ignore the manifest, process again.
        self._first_run(folder, fake, "tags")
        summary = run(folder, product_types=self.TYPES, force=True)
        assert client.log == []
        assert fake.calls == [("a.png", self.TYPES), ("b.png", self.TYPES)]
        assert summary["finished"] == []

    def test_output_says_what_was_finished_and_what_is_still_incomplete(
        self, folder, fake, client, capsys
    ):
        self._first_run(folder, fake, "tags", auto_publish=True)
        client.fail_tags = {"prod4"}
        capsys.readouterr()
        run(folder, product_types=self.TYPES, auto_publish=True)
        out = capsys.readouterr().out

        assert "a.png — finishing incomplete products" in out
        assert "✓ FINISHED mug: product prod2 — tags set and published" in out
        assert "✗ STILL INCOMPLETE mug: product prod4 is still incomplete" in out
        assert "tags boom again" in out
        summary_text = out.split("Summary", 1)[1]
        assert "Finished:  1" in summary_text
        assert "a.png: mug product prod2 — tags set and published" in summary_text
        assert "Still incomplete: 1" in summary_text
        assert "b.png: mug product prod4" in summary_text


class TestFinishEntriesWithoutStoredTags:
    """Incomplete entries written before ``pending`` (and tags) were stored."""

    def _write(self, folder, step):
        entry = {
            "timestamp": 1.0, "hint": "", "product_ids": ["old1"],
            "results": [{
                "product_type": "mug", "title": "t", "status": "error",
                "product_id": "old1", "mockups": [], "step": step,
                "message": f"Product was created but {step} failed: boom",
                "seo": {"title": "t", "tags": ["s1"], "description": "d"},
            }],
            "products": {"mug": {
                "status": "incomplete", "product_ids": ["old1"],
                "error": f"Product was created but {step} failed: boom",
            }},
        }
        path = folder / batch.MANIFEST_NAME
        path.write_text(
            json.dumps({"processed": {"a.png": entry, "b.png": entry}}),
            encoding="utf-8",
        )
        return path

    def test_publish_failure_is_finished_without_tags(self, folder, fake, client):
        self._write(folder, "publish")
        summary = run(folder, product_types=["mug"], auto_publish=True)

        assert fake.calls == []
        assert client.log == [("publish", "old1"), ("publish", "old1")]
        assert summary["processed"] == ["a.png", "b.png"]
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["products"]["mug"] == {
            "status": "done", "product_ids": ["old1"],
        }
        assert entry["results"][0]["status"] == "publishing"

    def test_tag_failure_still_needs_attention(
        self, folder, fake, client, capsys
    ):
        path = self._write(folder, "tags")
        before = path.read_bytes()
        summary = run(folder, product_types=["mug"], auto_publish=True)

        assert fake.calls == [] and client.log == []  # no guessing of tags
        assert path.read_bytes() == before
        assert summary["processed"] == [] and summary["finished"] == []
        assert [f["file"] for f in summary["failed"]] == ["a.png", "b.png"]
        assert summary["failed"][0]["error"] == (
            "mug: product old1 already exists but is incomplete "
            "(Product was created but tags failed: boom); not recreated to "
            "avoid a duplicate — finish it in Printify (set tags / publish "
            "it there)"
        )
        assert [f["product_id"] for f in summary["incomplete"]] == ["old1", "old1"]
        out = capsys.readouterr().out
        assert "a.png — needs attention" in out
        assert "Still incomplete: 2" in out

    def test_entry_without_products_key_is_read_from_results(
        self, folder, fake, client
    ):
        path = self._write(folder, "publish")
        data = json.loads(path.read_text(encoding="utf-8"))
        for entry in data["processed"].values():
            del entry["products"]
        path.write_text(json.dumps(data), encoding="utf-8")

        summary = run(folder, product_types=["mug"], auto_publish=True)
        assert client.log == [("publish", "old1"), ("publish", "old1")]
        assert summary["processed"] == ["a.png", "b.png"]

    def test_unknown_step_is_not_guessed(self, folder, fake, client):
        path = self._write(folder, "publish")
        data = json.loads(path.read_text(encoding="utf-8"))
        for entry in data["processed"].values():
            entry["results"] = []  # nothing says which step failed
        path.write_text(json.dumps(data), encoding="utf-8")
        before = path.read_bytes()

        summary = run(folder, product_types=["mug"], auto_publish=True)
        assert client.log == [] and fake.calls == []
        assert path.read_bytes() == before
        assert [f["file"] for f in summary["failed"]] == ["a.png", "b.png"]


# ── (3) old-format manifests ─────────────────────────────────────────

OLD_ENTRY = {
    "timestamp": 1776487199.3,
    "product_ids": ["69e30b1e2ee4a8da490a9023"],
    "hint": "angel number 111",
    "results": [{
        "product_type": "phone_case",
        "product_id": "69e30b1e2ee4a8da490a9023",
        "title": "Angel Number 111",
        "status": "created",
        "mockups": [],
        "collection": "Angel Numbers",
    }],
}


class TestOldFormat:
    def _write(self, folder, entries):
        (folder / batch.MANIFEST_NAME).write_text(
            json.dumps({"processed": entries}, indent=2), encoding="utf-8"
        )

    def test_recorded_product_type_is_done(self, folder, fake):
        self._write(folder, {"a.png": OLD_ENTRY, "b.png": OLD_ENTRY})
        before = (folder / batch.MANIFEST_NAME).read_bytes()
        summary = run(folder, product_types=["phone_case"])
        assert fake.calls == []
        assert summary["skipped"] == ["a.png", "b.png"]
        assert (folder / batch.MANIFEST_NAME).read_bytes() == before

    def test_only_missing_type_is_created_and_old_ids_kept(self, folder, fake):
        self._write(folder, {"a.png": OLD_ENTRY, "b.png": OLD_ENTRY})
        run(folder, product_types=["phone_case", "mug"])
        assert fake.calls == [("a.png", ["mug"]), ("b.png", ["mug"])]
        entry = manifest_of(folder)["processed"]["a.png"]
        assert entry["product_ids"][0] == "69e30b1e2ee4a8da490a9023"
        assert entry["products"]["phone_case"] == {
            "status": "done", "product_ids": ["69e30b1e2ee4a8da490a9023"],
        }
        assert entry["products"]["mug"]["status"] == "done"
        assert OLD_ENTRY["results"][0] in entry["results"]

    def test_entry_without_product_types_is_done_for_everything(self, folder, fake):
        bare = {"timestamp": 1.0, "product_ids": ["x1"], "hint": ""}
        self._write(folder, {"a.png": bare, "b.png": dict(bare, results=[])})
        summary = run(folder, product_types=["tshirt", "mug"])
        assert fake.calls == []
        assert summary["skipped"] == ["a.png", "b.png"]

    @pytest.mark.parametrize(
        "name", ["angel_numbers", "motivational_quotes", "zodiac_signs"]
    )
    def test_committed_manifests_are_read_as_done(self, name):
        # Read-only: the committed manifests hold real product IDs.
        path = REPO_ROOT / name / batch.MANIFEST_NAME
        if not path.exists():
            pytest.skip("committed manifest not present")
        manifest = batch.load_manifest(path)
        assert manifest["processed"]
        for rel, entry in manifest["processed"].items():
            recorded = batch.recorded_products(entry)
            assert recorded is not None
            for pt, rec in recorded.items():
                assert rec["status"] == "done", (rel, pt)
                assert rec["product_ids"]
            all_ids = [i for rec in recorded.values() for i in rec["product_ids"]]
            assert sorted(all_ids) == sorted(entry["product_ids"])


# ── atomic write ─────────────────────────────────────────────────────

def test_manifest_write_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / batch.MANIFEST_NAME
    batch.save_manifest(path, {"processed": {"a.png": {"product_ids": ["p1"]}}})
    before = path.read_bytes()

    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        replaced.append((str(src), str(dst)))
        raise OSError("crash")

    monkeypatch.setattr(os, "replace", spy)
    with pytest.raises(OSError):
        batch.save_manifest(path, {"processed": {}})
    monkeypatch.setattr(os, "replace", real_replace)

    assert replaced and replaced[0][1] == str(path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [batch.MANIFEST_NAME]
