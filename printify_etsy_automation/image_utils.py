"""Image preprocessing utilities for print-on-demand.

Provides:
- Background removal (via rembg when installed, otherwise skipped)
- Auto-crop to remove transparent/white borders
- Aspect ratio padding to match a target print area
- Format conversion (WEBP/BMP/etc. → PNG)
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Optional


def preprocess_image(
    image_path: Optional[str] = None,
    image_bytes: Optional[bytes] = None,
    remove_bg: bool = False,
    auto_crop: bool = True,
    target_aspect: Optional[tuple[int, int]] = None,
    output_format: str = "PNG",
) -> tuple[bytes, str]:
    """Run preprocessing pipeline on an image.

    Args:
        image_path: Path to source image.
        image_bytes: Raw image bytes (alternative to path).
        remove_bg: Attempt background removal via rembg.
        auto_crop: Trim transparent/white borders.
        target_aspect: (width, height) aspect ratio to pad to,
            e.g. (3153, 3995) for a t-shirt print area.
        output_format: Output format (PNG, JPEG, WEBP).

    Returns:
        Tuple of (processed_bytes, filename).
    """
    try:
        from PIL import Image
    except ImportError:
        raise RuntimeError(
            "Pillow is required for image preprocessing. "
            "Run: pip install Pillow"
        )

    # Load image
    if image_path:
        img = Image.open(image_path)
        base_name = Path(image_path).stem
    elif image_bytes:
        img = Image.open(io.BytesIO(image_bytes))
        base_name = "design"
    else:
        raise ValueError("Provide image_path or image_bytes")

    # Ensure RGBA for transparency operations
    if img.mode != "RGBA":
        img = img.convert("RGBA")

    steps = []

    # Step 1: Background removal
    if remove_bg:
        img = _remove_background(img)
        steps.append("bg_removed")

    # Step 2: Auto-crop transparent/white borders
    if auto_crop:
        cropped = _auto_crop(img)
        if cropped.size != img.size:
            steps.append(f"cropped_{cropped.size[0]}x{cropped.size[1]}")
        img = cropped

    # Step 3: Pad to target aspect ratio
    if target_aspect:
        img = _pad_to_aspect(img, target_aspect[0], target_aspect[1])
        steps.append(f"padded_{img.size[0]}x{img.size[1]}")

    # Step 4: Convert format
    fmt = output_format.upper()
    if fmt == "JPEG":
        # JPEG doesn't support transparency
        if img.mode == "RGBA":
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            img = background
        ext = ".jpg"
    elif fmt == "WEBP":
        ext = ".webp"
    else:
        fmt = "PNG"
        ext = ".png"

    buf = io.BytesIO()
    img.save(buf, format=fmt, quality=95)
    filename = f"{base_name}_processed{ext}"

    info = ", ".join(steps) if steps else "no changes"
    print(f"  [preprocess] {info} → {img.size[0]}x{img.size[1]}px {fmt}")

    return buf.getvalue(), filename


def _remove_background(img):
    """Remove background using rembg. Returns image with transparent bg."""
    try:
        from rembg import remove
    except ImportError:
        print(
            "  [preprocess] rembg not installed, skipping bg removal. "
            "Run: pip install rembg"
        )
        return img

    buf_in = io.BytesIO()
    img.save(buf_in, format="PNG")
    buf_out = remove(buf_in.getvalue())
    from PIL import Image
    return Image.open(io.BytesIO(buf_out)).convert("RGBA")


def _auto_crop(img, threshold: int = 10):
    """Crop transparent or near-white borders.

    Uses the alpha channel if present; otherwise detects near-white pixels.
    """
    from PIL import Image

    if img.mode == "RGBA":
        # Crop based on alpha channel
        alpha = img.split()[3]
        bbox = alpha.getbbox()
    else:
        # Crop based on near-white detection
        grayscale = img.convert("L")
        # Invert: white becomes 0, content becomes bright
        from PIL import ImageOps
        inverted = ImageOps.invert(grayscale)
        bbox = inverted.getbbox()

    if bbox:
        return img.crop(bbox)
    return img


def _pad_to_aspect(img, target_w: int, target_h: int):
    """Pad the image with transparency to match the target aspect ratio.

    Centers the image within the padded canvas. Does not upscale.
    """
    from PIL import Image

    img_w, img_h = img.size
    img_ratio = img_w / img_h
    target_ratio = target_w / target_h

    if abs(img_ratio - target_ratio) < 0.01:
        # Already close enough
        return img

    if img_ratio > target_ratio:
        # Image is wider than target — pad vertically
        new_w = img_w
        new_h = int(img_w / target_ratio)
    else:
        # Image is taller than target — pad horizontally
        new_h = img_h
        new_w = int(img_h * target_ratio)

    canvas = Image.new("RGBA", (new_w, new_h), (0, 0, 0, 0))
    offset_x = (new_w - img_w) // 2
    offset_y = (new_h - img_h) // 2
    canvas.paste(img, (offset_x, offset_y))
    return canvas
