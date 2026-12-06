"""Batch publisher: process every image in a folder.

Reads images (png/jpg/jpeg/webp) from a folder, generates SEO per image,
and either publishes through Printify or prints a dry-run preview.
Progress is persisted to a `batch_manifest.json` in the folder so a
crashed or interrupted run resumes cleanly.

Manifest format (per image, under ``processed``)::

    {
      "timestamp": ..., "hint": ..., "product_ids": [...], "results": [...],
      "products": {
        "<product_type>": {
          "status": "done" | "failed" | "incomplete",
          "product_ids": [...],
          "error": "..."            # only when not done
        }
      }
    }

``done`` product types are never created again. ``failed`` ones (nothing
was created) are retried on the next run. ``incomplete`` ones (a product
exists but a later step such as tags/publish failed) are reported but not
recreated, to avoid duplicate listings. Entries written before the
``products`` key existed are read from their ``results`` list; an entry
that records no product types at all counts as done for every type.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from .publisher import publish_design
from .registry import atomic_write_json
from .seo import generate_seo_per_product


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MANIFEST_NAME = "batch_manifest.json"
HINTS_NAME = "hints.txt"


def scan_folder(folder: Path, recursive: bool = False) -> list[Path]:
    """Return image files in folder, sorted by name."""
    if recursive:
        candidates = [p for p in folder.rglob("*") if p.is_file()]
    else:
        candidates = [p for p in folder.iterdir() if p.is_file()]
    images = [p for p in candidates if p.suffix.lower() in IMAGE_EXTENSIONS]
    return sorted(images)


def load_hints(folder: Path, hints_path: Optional[Path]) -> dict[str, str]:
    """Load per-filename hints from a "filename: hint text" file.

    Blank lines and lines starting with ``#`` are ignored. Lookups are
    tried against both the relative path and the bare filename.
    """
    path = hints_path if hints_path else folder / HINTS_NAME
    if not path.exists():
        return {}
    hints: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        name, hint = line.split(":", 1)
        hints[name.strip()] = hint.strip()
    return hints


def load_manifest(path: Path) -> dict:
    if not path.exists():
        return {"processed": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"processed": {}}
    data.setdefault("processed", {})
    return data


def save_manifest(path: Path, data: dict) -> None:
    """Write the manifest atomically (temp file + os.replace)."""
    atomic_write_json(path, data)


SUCCESS_STATUSES = {"created", "publishing"}


def _summarise_results(results: list[dict], product_types: list[str]) -> dict:
    """Reduce publish results to a per-product-type status record."""
    summary: dict[str, dict] = {}
    for pt in product_types:
        rows = [r for r in results if r.get("product_type") == pt]
        ids = [r["product_id"] for r in rows if r.get("product_id")]
        errors = [r for r in rows if r.get("status") not in SUCCESS_STATUSES]
        if rows and not errors:
            status = "done"
        elif ids:
            status = "incomplete"
        else:
            status = "failed"
        record: dict = {"status": status, "product_ids": ids}
        if status != "done":
            record["error"] = "; ".join(
                str(r.get("message") or r.get("status") or "unknown error")
                for r in errors
            ) or "no result returned"
        summary[pt] = record
    return summary


def recorded_products(entry: dict) -> Optional[dict]:
    """Per-product-type status recorded for one manifest entry.

    Returns None for an old-format entry that records no product types:
    such an image is treated as done for every product type.
    """
    products = entry.get("products")
    if isinstance(products, dict):
        return products
    results = entry.get("results")
    typed = [
        r for r in (results if isinstance(results, list) else [])
        if isinstance(r, dict) and r.get("product_type")
    ]
    if not typed:
        return None
    types = list(dict.fromkeys(r["product_type"] for r in typed))
    return _summarise_results(typed, types)


def batch_publish(
    folder: str,
    product_types: Optional[list[str]] = None,
    use_seo: bool = True,
    seo_hint: str = "",
    hints_file: Optional[str] = None,
    manifest_file: Optional[str] = None,
    recursive: bool = False,
    force: bool = False,
    auto_publish: bool = False,
    rate_limit_sec: float = 1.0,
    dry_run: bool = False,
    collection: str = "",
) -> dict:
    """Publish every image in a folder.

    Args:
        folder: Path to a directory of images.
        product_types: Printify product keys (default: ["tshirt"]).
        use_seo: Enable SEO generation per image (default True).
        seo_hint: Global hint — used when no per-file hint is set.
        hints_file: Optional path to a hints.txt (defaults to folder/hints.txt).
        manifest_file: Optional manifest path (defaults to folder/batch_manifest.json).
        recursive: Recurse into sub-folders.
        force: Reprocess images (and product types) already in the manifest.
        auto_publish: If True, publish to Etsy; otherwise create drafts only.
        rate_limit_sec: Sleep between images to avoid API rate limits.
        dry_run: Skip all Printify calls, only run SEO locally. Never
            writes or alters the manifest.

    Returns:
        Summary dict with processed/skipped/failed file lists. An image is
        "processed" only when every requested product type is done; an
        image with any failed or incomplete product type is in "failed"
        (its successful product types are still recorded in the manifest).
    """
    folder_path = Path(folder).expanduser().resolve()
    if not folder_path.is_dir():
        raise ValueError(f"Folder not found: {folder_path}")

    product_types = product_types or ["tshirt"]
    images = scan_folder(folder_path, recursive=recursive)

    manifest_path = Path(manifest_file) if manifest_file else folder_path / MANIFEST_NAME
    manifest = load_manifest(manifest_path)
    hints = load_hints(
        folder_path, Path(hints_file) if hints_file else None
    )

    print(f"\n{'=' * 60}")
    print(f"  Batch publish")
    print(f"{'=' * 60}")
    print(f"  Folder:     {folder_path}")
    print(f"  Images:     {len(images)}")
    print(f"  Products:   {', '.join(product_types)}")
    print(f"  SEO:        {'on' if use_seo else 'off'}")
    print(f"  Auto-pub:   {'on' if auto_publish else 'off (drafts only)'}")
    print(f"  Dry run:    {'yes' if dry_run else 'no'}")
    print(f"  Manifest:   {manifest_path.name}")
    print(f"{'=' * 60}\n")

    if not images:
        print("  No images found. Nothing to do.\n")
        return {"processed": [], "skipped": [], "failed": []}

    processed: list[str] = []
    skipped: list[str] = []
    failed: list[dict] = []

    for i, img_path in enumerate(images, 1):
        rel = str(img_path.relative_to(folder_path))

        entry = manifest["processed"].get(rel)
        if not isinstance(entry, dict):
            entry = None
        recorded: dict = {}
        todo = list(product_types)
        blocked: list[str] = []  # product exists but a later step failed
        if entry is not None and not force:
            known = recorded_products(entry)
            if known is None:
                # Old-format entry without product types: done, as before.
                print(f"[{i}/{len(images)}] {rel} — skipped (already in manifest)")
                skipped.append(rel)
                continue
            recorded = known
            status_of = {
                pt: (recorded.get(pt) or {}).get("status") for pt in product_types
            }
            blocked = [pt for pt in product_types if status_of[pt] == "incomplete"]
            todo = [
                pt for pt in product_types
                if status_of[pt] not in ("done", "incomplete")
            ]

        blocked_errors = [
            f"{pt}: product {', '.join((recorded.get(pt) or {}).get('product_ids', []))} "
            f"already exists but is incomplete "
            f"({(recorded.get(pt) or {}).get('error', 'unknown error')}); "
            f"not recreated to avoid a duplicate — finish it in Printify "
            f"(set tags / publish it there)"
            for pt in blocked
        ]

        if not todo:
            if blocked_errors:
                print(f"[{i}/{len(images)}] {rel} — needs attention")
                for msg in blocked_errors:
                    print(f"  ✗ {msg}")
                failed.append({"file": rel, "error": "; ".join(blocked_errors)})
            else:
                print(f"[{i}/{len(images)}] {rel} — skipped (already in manifest)")
                skipped.append(rel)
            continue

        hint = hints.get(rel) or hints.get(img_path.name) or seo_hint
        print(f"[{i}/{len(images)}] {rel}")
        if hint:
            print(f"  hint: {hint!r}")
        if len(todo) < len(product_types):
            print(f"  resuming — still to create: {', '.join(todo)}")

        try:
            if dry_run:
                # Same per-product SEO a real run would use.
                metas = generate_seo_per_product(
                    image_path=str(img_path),
                    hint=hint,
                    product_types=todo,
                )
                for pt, meta in metas.items():
                    print(f"  [dry-run] SEO for {pt} ({meta.source}):")
                    print(f"    title: {meta.title}")
                    print(f"    tags:  {meta.tags}")
                # A dry run creates nothing, so nothing is recorded: the
                # manifest is only ever written by a real run.
                processed.append(rel)
                continue

            results = publish_design(
                image_path=str(img_path),
                product_types=todo,
                use_seo=use_seo,
                seo_hint=hint,
                auto_publish=auto_publish,
                collection=collection,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ FAILED: {exc}")
            failed.append({"file": rel, "error": str(exc)})
        else:
            summary = _summarise_results(results, todo)
            if entry is not None and not force:
                new_entry = dict(entry)
                products = dict(recorded)
                kept_results = [
                    r for r in entry.get("results", [])
                    if not (isinstance(r, dict) and r.get("product_type") in todo)
                ]
                product_ids = list(entry.get("product_ids", []))
            else:
                new_entry, products, kept_results, product_ids = {}, {}, [], []
            products.update(summary)
            for rec in summary.values():
                for pid in rec["product_ids"]:
                    if pid not in product_ids:
                        product_ids.append(pid)
            new_entry.update(
                {
                    "timestamp": time.time(),
                    "product_ids": product_ids,
                    "hint": hint,
                    "results": kept_results + results,
                    "products": products,
                }
            )
            manifest["processed"][rel] = new_entry
            # Persist after each image so a crash doesn't lose progress.
            save_manifest(manifest_path, manifest)

            errors = blocked_errors + [
                f"{pt}: {rec.get('error', 'unknown error')}"
                for pt, rec in summary.items()
                if rec["status"] != "done"
            ]
            if errors:
                for msg in errors:
                    print(f"  ✗ FAILED {msg}")
                failed.append({"file": rel, "error": "; ".join(errors)})
            else:
                processed.append(rel)

        if i < len(images) and rate_limit_sec > 0 and not dry_run:
            time.sleep(rate_limit_sec)

    print(f"\n{'=' * 60}")
    print(f"  Summary")
    print(f"{'=' * 60}")
    print(f"  Processed: {len(processed)}")
    print(f"  Skipped:   {len(skipped)}  (already in manifest)")
    print(f"  Failed:    {len(failed)}")
    if failed:
        print(f"  Errors:")
        for f in failed:
            print(f"    - {f['file']}: {f['error']}")
    print(f"  Manifest:  {manifest_path}")
    print(f"{'=' * 60}\n")

    return {
        "processed": processed,
        "skipped": skipped,
        "failed": failed,
        "manifest_path": str(manifest_path),
    }
