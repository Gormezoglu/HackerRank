"""Batch publisher: process every image in a folder.

Reads images (png/jpg/jpeg/webp) from a folder, generates SEO per image,
and either publishes through Printify or prints a dry-run preview.
Progress is persisted to a `batch_manifest.json` in the folder so a
crashed or interrupted run resumes cleanly.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from .publisher import publish_design
from .seo import generate_seo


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
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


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
        force: Reprocess images already in the manifest.
        auto_publish: If True, publish to Etsy; otherwise create drafts only.
        rate_limit_sec: Sleep between images to avoid API rate limits.
        dry_run: Skip all Printify calls, only run SEO locally.

    Returns:
        Summary dict with processed/skipped/failed file lists.
    """
    folder_path = Path(folder).expanduser().resolve()
    if not folder_path.is_dir():
        raise ValueError(f"Folder not found: {folder_path}")

    product_types = product_types or ["tshirt"]
    images = scan_folder(folder_path, recursive=recursive)

    manifest_path = Path(manifest_file) if manifest_file else folder_path / MANIFEST_NAME
    manifest = load_manifest(manifest_path) if not force else {"processed": {}}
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

        if rel in manifest["processed"] and not force:
            print(f"[{i}/{len(images)}] {rel} — skipped (already in manifest)")
            skipped.append(rel)
            continue

        hint = hints.get(rel) or hints.get(img_path.name) or seo_hint
        print(f"[{i}/{len(images)}] {rel}")
        if hint:
            print(f"  hint: {hint!r}")

        try:
            if dry_run:
                meta = generate_seo(
                    image_path=str(img_path),
                    hint=hint,
                    product_types=product_types,
                )
                print(f"  [dry-run] SEO ({meta.source}):")
                print(f"    title: {meta.title}")
                print(f"    tags:  {meta.tags}")
                results = [
                    {
                        "product_type": pt,
                        "status": "dry-run",
                        "seo": meta.as_dict(),
                    }
                    for pt in product_types
                ]
            else:
                results = publish_design(
                    image_path=str(img_path),
                    product_types=product_types,
                    use_seo=use_seo,
                    seo_hint=hint,
                    auto_publish=auto_publish,
                    collection=collection,
                )

            product_ids = [
                r["product_id"] for r in results if r.get("product_id")
            ]
            manifest["processed"][rel] = {
                "timestamp": time.time(),
                "product_ids": product_ids,
                "hint": hint,
                "results": results,
            }
            processed.append(rel)
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ FAILED: {exc}")
            failed.append({"file": rel, "error": str(exc)})

        # Persist manifest after each image so a crash doesn't lose progress.
        save_manifest(manifest_path, manifest)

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
