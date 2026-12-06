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
          "error": "...",           # only when not done
          "pending": [              # only when incomplete: one per product
            {"product_id": "...", "step": "tags" | "publish",
             "tags": [...], "error": "..."}
          ]
        }
      }
    }

``done`` product types are never created again. ``failed`` ones (nothing
was created) are retried on the next run. ``incomplete`` ones (a product
exists but its tag update or publish step failed) are never recreated, to
avoid duplicate listings; instead the next run finishes each ``pending``
product in place: a failed ``tags`` step sets the stored tags and then
publishes if the run asks for it, a failed ``publish`` step publishes if
the run asks for it. A product that cannot be finished from what is stored
(an incomplete entry written before ``pending`` existed whose tag step
failed: its tags were not recorded) is only reported. Entries written
before the ``products`` key existed are read from their ``results`` list;
an entry that records no product types at all counts as done for every
type.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from .publisher import finish_product, publish_design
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
            record["error"] = "; ".join(_row_error(r) for r in errors) or (
                "no result returned"
            )
        if status == "incomplete":
            record["pending"] = [
                _pending_item(r) for r in errors if r.get("product_id")
            ]
            # Variants that never got a product cannot be finished later.
            uncreated = [_row_error(r) for r in errors if not r.get("product_id")]
            if uncreated:
                record["uncreated"] = uncreated
        summary[pt] = record
    return summary


def _row_error(row: dict) -> str:
    return str(row.get("message") or row.get("status") or "unknown error")


def _pending_item(row: dict) -> dict:
    """What is needed to finish the product of one failed result row."""
    tags = row.get("tags")
    return {
        "product_id": row["product_id"],
        "step": row.get("step"),
        "tags": list(tags) if isinstance(tags, list) else None,
        "error": _row_error(row),
    }


def pending_products(entry: dict, product_type: str, record: dict) -> list[dict]:
    """Unfinished products of one incomplete product type.

    Read from the record's ``pending`` list. Records written before that
    list existed fall back to the entry's ``results`` rows, which hold the
    failed step but no tags.
    """
    pending = record.get("pending")
    if isinstance(pending, list):
        return [
            dict(item) for item in pending
            if isinstance(item, dict) and item.get("product_id")
        ]
    results = entry.get("results")
    rows = {
        r["product_id"]: r
        for r in (results if isinstance(results, list) else [])
        if isinstance(r, dict)
        and r.get("product_type") == product_type
        and r.get("product_id")
    }
    items = []
    for pid in record.get("product_ids", []):
        row = rows.get(pid)
        if row is None:
            items.append({
                "product_id": pid, "step": None, "tags": None,
                "error": record.get("error", "unknown error"),
            })
        elif row.get("status") not in SUCCESS_STATUSES:
            items.append(_pending_item(row))
    return items


def can_finish(item: dict) -> bool:
    """True when the stored data is enough to finish the product."""
    if item.get("step") == "publish":
        return True  # tags were already set; nothing else is needed
    return item.get("step") == "tags" and bool(item.get("tags"))


def _finish_plan(step: str, auto_publish: bool, done: bool = False) -> str:
    """Describe what finishing will do (or, with done, did) for a product
    whose given step failed earlier."""
    if step == "tags":
        if auto_publish:
            return "tags set and published" if done else "set tags and publish"
        return (
            "tags set, kept as a draft (no --publish)" if done
            else "set tags, keep as a draft (no --publish)"
        )
    if auto_publish:
        return "published" if done else "publish"
    return (
        "kept as a draft (tags already set, no --publish)" if done
        else "keep as a draft (tags already set, no --publish)"
    )


def _update_result_row(
    results: list, product_type: str, product_id: str, outcome: dict
) -> list:
    """Return results with the row of one product updated after finishing."""
    updated = []
    for row in results:
        if (
            isinstance(row, dict)
            and row.get("product_type") == product_type
            and row.get("product_id") == product_id
        ):
            if outcome["status"] in SUCCESS_STATUSES:
                row = {
                    k: v for k, v in row.items()
                    if k not in ("step", "message", "tags")
                }
                row["status"] = outcome["status"]
            else:
                row = dict(
                    row, status="error", step=outcome["step"],
                    message=outcome["message"],
                )
        updated.append(row)
    return updated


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
            Also decides whether an incomplete product is published when
            it is finished.
        rate_limit_sec: Sleep between images to avoid API rate limits.
        dry_run: Skip all Printify calls, only run SEO locally. Never
            writes or alters the manifest; incomplete products are not
            finished, only listed.

    Returns:
        Summary dict with processed/skipped/failed file lists. An image is
        "processed" only when every requested product type is done; an
        image with any failed or incomplete product type is in "failed"
        (its successful product types are still recorded in the manifest).
        "finished" lists the existing incomplete products this run
        completed, "would_finish" the ones a dry run would complete and
        "incomplete" the ones that are still incomplete; each item has
        file, product_type, product_id and action or error.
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
        return {
            "processed": [], "skipped": [], "failed": [],
            "finished": [], "would_finish": [], "incomplete": [],
        }

    processed: list[str] = []
    skipped: list[str] = []
    failed: list[dict] = []
    finished: list[dict] = []      # incomplete products completed by this run
    would_finish: list[dict] = []  # same, for a dry run
    incomplete: list[dict] = []    # products that are still incomplete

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
            recorded = dict(known)
            status_of = {
                pt: (recorded.get(pt) or {}).get("status") for pt in product_types
            }
            blocked = [pt for pt in product_types if status_of[pt] == "incomplete"]
            todo = [
                pt for pt in product_types
                if status_of[pt] not in ("done", "incomplete")
            ]

        # Incomplete product types: finish what the stored data allows on
        # the existing product; never create a second one.
        pending = {
            pt: pending_products(entry, pt, recorded[pt]) for pt in blocked
        }
        has_finishable = any(
            can_finish(item) for items in pending.values() for item in items
        )
        header_printed = False
        if has_finishable:
            print(f"[{i}/{len(images)}] {rel} — finishing incomplete products")
            header_printed = True
        elif blocked and not todo:
            print(f"[{i}/{len(images)}] {rel} — needs attention")
            header_printed = True

        blocked_errors: list[str] = []
        unprinted: list[str] = []  # blocked errors not shown yet
        new_results = list(entry.get("results", [])) if blocked else []
        for pt in blocked:
            rec = recorded[pt]
            remaining: list[dict] = []
            stuck: list[dict] = []  # cannot be finished from stored data
            for item in pending[pt]:
                pid = item["product_id"]
                if not can_finish(item):
                    stuck.append(item)
                    remaining.append(item)
                    continue
                plan = _finish_plan(item["step"], auto_publish)
                if dry_run:
                    print(f"  [dry-run] would finish {pt} product {pid}: {plan}")
                    would_finish.append({
                        "file": rel, "product_type": pt,
                        "product_id": pid, "action": plan,
                    })
                    continue
                print(f"  finishing {pt} product {pid}: {plan}")
                try:
                    outcome = finish_product(
                        product_id=pid,
                        step=item["step"],
                        tags=item.get("tags"),
                        auto_publish=auto_publish,
                    )
                except Exception as exc:  # noqa: BLE001
                    outcome = {"status": "error", "message": str(exc)}
                if outcome.get("status") in SUCCESS_STATUSES:
                    action = _finish_plan(item["step"], auto_publish, done=True)
                    print(f"  ✓ FINISHED {pt}: product {pid} — {action}")
                    finished.append({
                        "file": rel, "product_type": pt,
                        "product_id": pid, "action": action,
                    })
                else:
                    outcome = {
                        "status": "error",
                        "step": outcome.get("step") or item["step"],
                        "message": str(
                            outcome.get("message") or "unknown error"
                        ),
                    }
                    # Same stored data, new error; the step moves on to
                    # "publish" when the tags went through this time.
                    item = dict(
                        item, step=outcome["step"], error=outcome["message"]
                    )
                    remaining.append(item)
                    msg = (
                        f"{pt}: product {pid} is still incomplete "
                        f"({item['error']}); not recreated — the next run "
                        f"will try to finish it again"
                    )
                    print(f"  ✗ STILL INCOMPLETE {msg}")
                    blocked_errors.append(msg)
                    incomplete.append({
                        "file": rel, "product_type": pt,
                        "product_id": pid, "error": item["error"],
                    })
                new_results = _update_result_row(new_results, pt, pid, outcome)

            if stuck:
                msg = (
                    f"{pt}: product {', '.join(it['product_id'] for it in stuck)} "
                    f"already exists but is incomplete "
                    f"({'; '.join(str(it.get('error') or 'unknown error') for it in stuck)}); "
                    f"not recreated to avoid a duplicate — finish it in Printify "
                    f"(set tags / publish it there)"
                )
                blocked_errors.append(msg)
                if header_printed:
                    print(f"  ✗ {msg}")
                else:
                    unprinted.append(msg)
                incomplete.extend(
                    {
                        "file": rel, "product_type": pt,
                        "product_id": it["product_id"],
                        "error": str(it.get("error") or "unknown error"),
                    }
                    for it in stuck
                )

            if dry_run:
                continue
            ids = list(rec.get("product_ids", []))
            if remaining:
                recorded[pt] = {
                    "status": "incomplete",
                    "product_ids": ids,
                    "error": "; ".join(
                        str(it.get("error") or "unknown error")
                        for it in remaining
                    ),
                    "pending": remaining,
                }
                if rec.get("uncreated"):
                    recorded[pt]["uncreated"] = rec["uncreated"]
            elif rec.get("uncreated"):
                # Everything that exists is finished, but a variant was never
                # created: not done, and not recreated (that would duplicate).
                recorded[pt] = {
                    "status": "incomplete",
                    "product_ids": ids,
                    "error": "variant(s) never created: "
                    + "; ".join(str(e) for e in rec["uncreated"]),
                    "pending": [],
                    "uncreated": rec["uncreated"],
                }
            else:
                recorded[pt] = {"status": "done", "product_ids": ids}

        if has_finishable and not dry_run:
            # Persist right away: the creation step below may still fail.
            entry = dict(entry, results=new_results, products=recorded)
            manifest["processed"][rel] = entry
            save_manifest(manifest_path, manifest)

        if not todo:
            if blocked_errors:
                failed.append({"file": rel, "error": "; ".join(blocked_errors)})
            elif has_finishable:
                processed.append(rel)
            else:
                print(f"[{i}/{len(images)}] {rel} — skipped (already in manifest)")
                skipped.append(rel)
            if (
                has_finishable and not dry_run
                and i < len(images) and rate_limit_sec > 0
            ):
                time.sleep(rate_limit_sec)
            continue

        hint = hints.get(rel) or hints.get(img_path.name) or seo_hint
        if not header_printed:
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

            new_errors = [
                f"{pt}: {rec.get('error', 'unknown error')}"
                for pt, rec in summary.items()
                if rec["status"] != "done"
            ]
            for pt, rec in summary.items():
                # Created just now, but its tag/publish step failed.
                for item in rec.get("pending", []):
                    incomplete.append({
                        "file": rel, "product_type": pt,
                        "product_id": item["product_id"],
                        "error": item["error"],
                    })
            errors = blocked_errors + new_errors
            if errors:
                for msg in unprinted + new_errors:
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
    if finished:
        print(f"  Finished:  {len(finished)}  (existing incomplete products completed)")
        for f in finished:
            print(
                f"    - {f['file']}: {f['product_type']} product "
                f"{f['product_id']} — {f['action']}"
            )
    if would_finish:
        print(f"  Would finish: {len(would_finish)}  (dry run — nothing was changed)")
        for f in would_finish:
            print(
                f"    - {f['file']}: {f['product_type']} product "
                f"{f['product_id']} — {f['action']}"
            )
    if incomplete:
        print(f"  Still incomplete: {len(incomplete)}  (product exists, not recreated)")
        for f in incomplete:
            print(
                f"    - {f['file']}: {f['product_type']} product "
                f"{f['product_id']} — {f['error']}"
            )
    print(f"  Manifest:  {manifest_path}")
    print(f"{'=' * 60}\n")

    return {
        "processed": processed,
        "skipped": skipped,
        "failed": failed,
        "finished": finished,
        "would_finish": would_finish,
        "incomplete": incomplete,
        "manifest_path": str(manifest_path),
    }
