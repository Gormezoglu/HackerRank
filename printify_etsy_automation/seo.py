"""SEO helper: generate Etsy-optimized title, tags, description from an image.

Uses Anthropic's Claude (vision) when ANTHROPIC_API_KEY is set. Falls back to
a filename-based heuristic when unavailable. All Etsy limits are enforced:
    - title:       <= 140 chars
    - tags:        <= 13 tags, each <= 20 chars, comma-free
    - description: <= 1000 chars
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


ETSY_TITLE_LIMIT = 140
ETSY_DESCRIPTION_LIMIT = 1000
ETSY_MAX_TAGS = 13
ETSY_TAG_CHAR_LIMIT = 20

DEFAULT_MODEL = "claude-opus-4-6"

_SEO_SYSTEM_PROMPT = (
    "You write Etsy SEO metadata for print-on-demand products. "
    "Given a design image, return a JSON object with keys: "
    "title (<=140 chars, keyword-rich, human-friendly), "
    "tags (array of up to 13 short phrases, each <=20 chars, comma-free, lowercase), "
    "description (<=1000 chars, benefit-led, ends with a call-to-action). "
    "Respond with ONLY the JSON object, no prose, no code fences."
)


@dataclass
class SEOMetadata:
    title: str
    tags: list[str] = field(default_factory=list)
    description: str = ""
    source: str = "heuristic"  # "claude" or "heuristic"

    def as_dict(self) -> dict:
        return {
            "title": self.title,
            "tags": self.tags,
            "description": self.description,
            "source": self.source,
        }


# ── Public API ───────────────────────────────────────────────────────

def generate_seo(
    image_path: Optional[str] = None,
    image_bytes: Optional[bytes] = None,
    hint: str = "",
    product_types: Optional[list[str]] = None,
    api_key: str = "",
    model: str = DEFAULT_MODEL,
) -> SEOMetadata:
    """Generate SEO metadata for an image.

    Args:
        image_path: Local image path.
        image_bytes: In-memory image bytes (alternative to path).
        hint: Optional user hint ("minimalist cat illustration").
        product_types: Products the design targets (shapes wording).
        api_key: Anthropic API key (falls back to ANTHROPIC_API_KEY env var).
        model: Claude model identifier.

    Returns:
        SEOMetadata with title, tags, description, and source.
    """
    key = api_key or os.getenv("ANTHROPIC_API_KEY", "")
    if key:
        try:
            meta = _generate_via_claude(
                key=key,
                model=model,
                image_path=image_path,
                image_bytes=image_bytes,
                hint=hint,
                product_types=product_types or [],
            )
            return _enforce_etsy_limits(meta)
        except Exception as exc:  # noqa: BLE001
            # Any failure (missing SDK, network, JSON parse) falls back to
            # the deterministic heuristic so publishing is never blocked.
            print(f"  [seo] Claude generation failed, falling back: {exc}")

    return _enforce_etsy_limits(
        _generate_heuristic(
            image_path=image_path, hint=hint, product_types=product_types or []
        )
    )


# ── Claude path ──────────────────────────────────────────────────────

def _generate_via_claude(
    key: str,
    model: str,
    image_path: Optional[str],
    image_bytes: Optional[bytes],
    hint: str,
    product_types: list[str],
) -> SEOMetadata:
    try:
        from anthropic import Anthropic
    except ImportError as exc:
        raise RuntimeError(
            "anthropic SDK not installed. Run: pip install anthropic"
        ) from exc

    media_type, data_b64 = _encode_image(image_path, image_bytes)

    products_str = (
        f"Designed for: {', '.join(product_types)}." if product_types else ""
    )
    user_text = (
        f"{hint}\n{products_str}\nReturn JSON only.".strip()
        if hint or products_str
        else "Return JSON only."
    )

    client = Anthropic(api_key=key)
    resp = client.messages.create(
        model=model,
        max_tokens=1024,
        system=_SEO_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": data_b64,
                        },
                    },
                    {"type": "text", "text": user_text},
                ],
            }
        ],
    )

    text = "".join(
        block.text for block in resp.content if getattr(block, "type", "") == "text"
    ).strip()

    data = _parse_json_blob(text)
    tags = data.get("tags", []) or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    return SEOMetadata(
        title=str(data.get("title", "")).strip(),
        tags=[str(t).strip() for t in tags],
        description=str(data.get("description", "")).strip(),
        source="claude",
    )


def _encode_image(
    image_path: Optional[str], image_bytes: Optional[bytes]
) -> tuple[str, str]:
    if image_path:
        path = Path(image_path)
        raw = path.read_bytes()
        ext = path.suffix.lower().lstrip(".")
    elif image_bytes:
        raw = image_bytes
        ext = _sniff_ext(raw)
    else:
        raise ValueError("Provide image_path or image_bytes")

    media_type = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "gif": "image/gif",
        "webp": "image/webp",
    }.get(ext, "image/png")

    return media_type, base64.standard_b64encode(raw).decode("ascii")


def _sniff_ext(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "png"
    if raw.startswith(b"\xff\xd8"):
        return "jpeg"
    if raw.startswith(b"GIF"):
        return "gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return "png"


def _parse_json_blob(text: str) -> dict:
    """Extract the first JSON object from a response, tolerating stray prose."""
    # Strip common code-fence wrappers
    text = re.sub(r"^```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


# ── Heuristic fallback ───────────────────────────────────────────────

# Category tag per product type. The SEO metadata is generated once and
# reused across every product in a multi-product publish, so we add a
# category tag per selected product rather than naming a single product.
_PRODUCT_CATEGORY_TAGS: dict[str, str] = {
    "tshirt": "apparel",
    "hoodie": "apparel",
    "sweatshirt": "apparel",
    "phone_case": "phone accessory",
    "mug": "drinkware",
    "tote": "tote bag",
    "poster": "wall art",
    "canvas": "wall art",
    "sticker": "sticker",
}


def _generate_heuristic(
    image_path: Optional[str], hint: str, product_types: list[str]
) -> SEOMetadata:
    stem = Path(image_path).stem if image_path else "design"
    # Split on non-alphanumeric, drop empties
    words = [w for w in re.split(r"[^a-zA-Z0-9]+", stem) if w]
    base_phrase = " ".join(words).strip().title() or "Custom Design"

    if hint:
        base_phrase = f"{hint.strip().title()}"

    # Product-neutral title: the same SEO string is reused across every
    # product in a multi-product publish, so naming a specific product
    # (e.g. "Custom Tshirt Print") would mislead the other listings.
    title = f"{base_phrase} — Custom Print Design"

    category_tags = _dedupe(
        [
            _PRODUCT_CATEGORY_TAGS[pt]
            for pt in product_types
            if pt in _PRODUCT_CATEGORY_TAGS
        ]
    )

    tags = _dedupe(
        [w.lower() for w in words if len(w) >= 2]
        + [
            "custom design",
            "gift idea",
            "unique print",
            "handmade",
            *category_tags,
            "printed",
        ]
    )[:ETSY_MAX_TAGS]

    description = (
        f"{base_phrase}: a unique custom design, printed on demand with care. "
        f"Perfect as a gift or a treat for yourself. Ships fast with premium "
        f"print quality. Order yours today!"
    )

    return SEOMetadata(
        title=title, tags=tags, description=description, source="heuristic"
    )


def _dedupe(items: list[str]) -> list[str]:
    seen = set()
    out = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


# ── Etsy limits ──────────────────────────────────────────────────────

def _enforce_etsy_limits(meta: SEOMetadata) -> SEOMetadata:
    title = meta.title or "Custom Design"
    if len(title) > ETSY_TITLE_LIMIT:
        title = title[: ETSY_TITLE_LIMIT - 1].rstrip() + "…"

    cleaned_tags: list[str] = []
    for tag in meta.tags or []:
        # The character-class filter already strips commas and other
        # punctuation Etsy rejects, leaving only word chars, spaces, and hyphens.
        tag = re.sub(r"[^\w\s-]", "", str(tag)).strip()
        if not tag:
            continue
        if len(tag) > ETSY_TAG_CHAR_LIMIT:
            tag = tag[:ETSY_TAG_CHAR_LIMIT].strip()
        if tag:
            cleaned_tags.append(tag)
    cleaned_tags = _dedupe(cleaned_tags)[:ETSY_MAX_TAGS]

    description = meta.description or ""
    if len(description) > ETSY_DESCRIPTION_LIMIT:
        description = description[: ETSY_DESCRIPTION_LIMIT - 1].rstrip() + "…"

    return SEOMetadata(
        title=title,
        tags=cleaned_tags,
        description=description,
        source=meta.source,
    )
