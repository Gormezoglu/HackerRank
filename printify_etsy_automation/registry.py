"""Local tracking registry: collection and A/B membership per product.

Etsy tags are public and limited to 13, so tracking data is not stored in
tags. Instead every product created by the publisher is recorded in a
JSON file keyed by Printify product ID::

    {
      "version": 1,
      "products": {
        "<printify product id>": {
          "collection": "Angel Numbers",
          "ab_experiment": "<id shared by all variants of one design + product type>",
          "ab_label": "A",
          "product_type": "phone_case",
          "source_image": "angel_111.png",
          "created_at": "2026-01-01T12:00:00+00:00"
        }
      }
    }

The file location comes from ``config.TRACKING_REGISTRY_PATH``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Union

from . import config

try:  # POSIX only; on other platforms we fall back to the in-process lock.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

REGISTRY_VERSION = 1

_thread_lock = threading.Lock()

PathLike = Union[str, Path]


class RegistryError(RuntimeError):
    """The registry file exists but cannot be read safely."""


def registry_path(path: Optional[PathLike] = None) -> Path:
    """Resolve the registry path (explicit argument wins over config)."""
    return Path(path) if path else Path(config.TRACKING_REGISTRY_PATH)


def atomic_write_json(path: PathLike, data) -> None:
    """Write *data* as JSON to *path* via a temp file + ``os.replace``.

    A crash mid-write leaves the previous file intact instead of a
    truncated one.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_registry(path: Optional[PathLike] = None) -> dict[str, dict]:
    """Return ``{product_id: tracking_record}``.

    A missing file is an empty registry. A file that exists but is not a
    valid registry raises :class:`RegistryError` — it is never treated as
    empty, so a later write cannot silently wipe existing entries.
    """
    p = registry_path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"Cannot read tracking registry {p}: {exc}") from exc
    products = data.get("products") if isinstance(data, dict) else None
    if not isinstance(products, dict):
        raise RegistryError(
            f"Tracking registry {p} is not in the expected format."
        )
    return products


@contextmanager
def _locked(path: Path):
    """Serialize read-modify-write cycles across threads and processes."""
    with _thread_lock:
        if fcntl is None:
            yield
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(f"{path}.lock", "w") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)


def record_product(
    product_id: str,
    *,
    collection: str = "",
    ab_experiment: str = "",
    ab_label: str = "",
    product_type: str = "",
    source_image: str = "",
    created_at: Optional[str] = None,
    path: Optional[PathLike] = None,
) -> dict:
    """Add or replace the tracking record for *product_id*.

    Existing entries for other products are preserved; the file is
    rewritten atomically. ``created_at`` defaults to the current UTC time.
    """
    if not product_id:
        raise ValueError("product_id is required")
    p = registry_path(path)
    record = {
        "collection": collection,
        "ab_experiment": ab_experiment,
        "ab_label": ab_label,
        "product_type": product_type,
        "source_image": source_image,
        "created_at": created_at
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with _locked(p):
        products = load_registry(p)
        products[str(product_id)] = record
        atomic_write_json(p, {"version": REGISTRY_VERSION, "products": products})
    return record
