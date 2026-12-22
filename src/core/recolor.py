"""Recolor individual color regions while keeping shading and anti-aliased edges."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter, ImageMath

RGB = tuple[int, int, int]

# Anti-aliased edges are one to two pixels wide, so this radius reaches the neighbor color.
_EDGE_RADIUS = 2


@dataclass(frozen=True, slots=True)
class RecolorRule:
    """Replace one source color, either in a single connected region or image-wide.

    `seed` is the picked point relative to the image size (0..1), so the same rule applies
    to the downscaled preview and to the full-resolution export.
    """

    source_color: RGB
    target_color: RGB
    tolerance: int = 30
    contiguous: bool = False
    seed: tuple[float, float] | None = None


def seed_to_pixel(seed: tuple[float, float], size: tuple[int, int]) -> tuple[int, int]:
    """Convert a relative point into a valid pixel position."""
    width, height = size
    return (
        min(width - 1, max(0, int(seed[0] * width))),
        min(height - 1, max(0, int(seed[1] * height))),
    )


def _color_distance(rgb: Image.Image, color: RGB) -> Image.Image:
    r, g, b = ImageChops.difference(rgb, Image.new("RGB", rgb.size, color)).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b)


def _nearest_match(mask: Image.Image, seed: tuple[float, float]) -> tuple[int, int] | None:
    """Return the matching pixel closest to the seed, tolerating downscaling offsets."""
    width, height = mask.size
    seed_x, seed_y = seed_to_pixel(seed, mask.size)
    if mask.getpixel((seed_x, seed_y)):
        return (seed_x, seed_y)

    radius = 2 + max(width, height) // 512
    candidates = [
        (x, y)
        for y in range(max(0, seed_y - radius), min(height, seed_y + radius + 1))
        for x in range(max(0, seed_x - radius), min(width, seed_x + radius + 1))
        if mask.getpixel((x, y))
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda p: (p[0] - seed_x) ** 2 + (p[1] - seed_y) ** 2)


def _connected_region(mask: Image.Image, start: tuple[int, int]) -> Image.Image:
    """Keep only the 4-connected part of a 0/255 mask that contains `start`."""
    width, height = mask.size
    pending = bytearray(mask.tobytes())
    region = bytearray(len(pending))
    stack = [start]

    # Fill whole horizontal runs: much faster than visiting single pixels in Python.
    while stack:
        x, y = stack.pop()
        row = y * width
        if not pending[row + x]:
            continue
        left = pending.rfind(0, row, row + x) + 1 or row
        right = pending.find(0, row + x, row + width)
        if right == -1:
            right = row + width
        run = right - left
        region[left:right] = b"\xff" * run
        pending[left:right] = bytes(run)

        for next_y in (y - 1, y + 1):
            if not 0 <= next_y < height:
                continue
            offset = (next_y - y) * width
            pos, end = left + offset, right + offset
            while (pos := pending.find(255, pos, end)) != -1:
                stack.append((pos - next_y * width, next_y))
                pos = pending.find(0, pos, end)
                if pos == -1:
                    break

    return Image.frombytes("L", mask.size, bytes(region))


def _region_from_distance(
    distance: Image.Image, alpha: Image.Image, rule: RecolorRule
) -> Image.Image:
    tolerance = max(0, min(255, rule.tolerance))
    matching = distance.point([255 if d <= tolerance else 0 for d in range(256)])
    visible = alpha.point([0] + [255] * 255)
    mask = ImageChops.darker(matching, visible)
    if not rule.contiguous or rule.seed is None:
        return mask
    start = _nearest_match(mask, rule.seed)
    if start is None:
        return Image.new("L", mask.size, 0)
    return _connected_region(mask, start)


def color_region_mask(image: Image.Image, rule: RecolorRule) -> Image.Image:
    """Return a 0/255 mask of the pixels that belong to the region of a rule."""
    rgba = image.convert("RGBA")
    distance = _color_distance(rgba.convert("RGB"), rule.source_color)
    return _region_from_distance(distance, rgba.getchannel("A"), rule)


def _dilate(layer: Image.Image) -> Image.Image:
    # Repeated 3x3 passes equal one large window but are faster.
    for _ in range(_EDGE_RADIUS):
        layer = layer.filter(ImageFilter.MaxFilter(3))
    return layer


def _edge_weights(distance: Image.Image, region: Image.Image) -> Image.Image:
    """Return how much of the source color each pixel contains (255 = fully).

    An edge pixel is a blend of the source color and its neighbor. The largest distance
    nearby stands for the pure neighbor color, which gives the blend ratio.
    """
    neighbor = _dilate(distance)
    share = ImageMath.lambda_eval(
        lambda args: args["convert"](
            255 - args["d"] * 255 / args["max"](args["n"], 1),
            "L",
        ),
        d=distance,
        n=neighbor,
    )
    edge_band = _dilate(region)
    return ImageChops.lighter(region, ImageChops.darker(share, edge_band))


def recolor_regions(image: Image.Image, rules: Sequence[RecolorRule]) -> Image.Image:
    """Apply all rules to the original colors; where regions overlap, the last rule wins."""
    rgba = image.convert("RGBA")
    if not rules:
        return rgba

    original = rgba.convert("RGB")
    alpha = rgba.getchannel("A")
    # Transparent pixels carry arbitrary colors that must not influence the edge blending.
    transparent = alpha.point([255] + [0] * 255)
    result = original.copy()

    for rule in rules:
        distance = _color_distance(original, rule.source_color)
        distance.paste(0, mask=transparent)
        region = _region_from_distance(distance, alpha, rule)
        bbox = region.getbbox()
        if bbox is None:
            continue
        # Work on the region only; the margin covers the edge band and its neighbor colors.
        margin = 2 * _EDGE_RADIUS
        box = (
            max(0, bbox[0] - margin),
            max(0, bbox[1] - margin),
            min(rgba.width, bbox[2] + margin),
            min(rgba.height, bbox[3] + margin),
        )
        region = region.crop(box)
        weights = _edge_weights(distance.crop(box), region)

        # Shift colors instead of overwriting them, so shading and edges are preserved.
        base = Image.composite(original.crop(box), result.crop(box), region)
        channels = []
        for channel, source, target in zip(
            base.split(), rule.source_color, rule.target_color, strict=True
        ):
            delta = target - source
            shift = weights.point([round(w * abs(delta) / 255) for w in range(256)])
            combine = ImageChops.add if delta >= 0 else ImageChops.subtract
            channels.append(combine(channel, shift))
        result.paste(Image.merge("RGB", channels), box)

    recolored = result.convert("RGBA")
    recolored.putalpha(alpha)
    return recolored
