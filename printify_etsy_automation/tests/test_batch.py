"""Tests for batch.py — resume manifest behaviour (no live API)."""

import json
import os
from pathlib import Path

import pytest

from printify_etsy_automation import batch
from printify_etsy_automation.seo import SEOMetadata

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakePublisher:
    """Stand-in for publish_design; fails for configured product types."""

    def __init__(self):
        self.calls = []          # (image name, product_types)
        self.fail_create = set()  # product types that fail before creation
        self.fail_publish = set()  # product types created, then failing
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

    def test_created_but_unpublished_product_is_not_recreated(self, folder, fake):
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
        assert summary["processed"] == [] and summary["skipped"] == []
        assert [f["file"] for f in summary["failed"]] == ["a.png", "b.png"]
        assert mug_id in summary["failed"][0]["error"]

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
