from __future__ import annotations

import gzip
import io
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageChops, ImageOps

SVG_SUFFIXES: frozenset[str] = frozenset({".svg", ".svgz"})
DEFAULT_SVG_RENDER_SIZE: int = 1024
MAX_SVG_BYTES: int = 50 * 1024 * 1024  # 50 MiB safety limit for decompressed SVGZ

_CURRENT_COLOR_RE = re.compile(r"\bcurrentcolor\b", re.IGNORECASE)
_SVG_TAG_RE = re.compile(r"<svg(?:\s|>|/)", re.IGNORECASE)
_NUMERIC_LENGTH_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*([a-z%]*)\s*$", re.IGNORECASE)
_ENTITY_DECL_RE = re.compile(r"<!ENTITY\b", re.IGNORECASE)


class SvgRenderError(ValueError):
    """Raised when an SVG file or markup cannot be parsed or rasterized."""


def is_svg_path(path: Path) -> bool:
    """Return True if the path has an .svg or .svgz suffix."""
    return path.suffix.lower() in SVG_SUFFIXES


def is_svg_markup(text: str) -> bool:
    """Return True if the given string appears to contain an SVG root element."""
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped.startswith("<"):
        return False
    return _SVG_TAG_RE.search(stripped[:4096]) is not None


def _decode_svg_bytes(raw: bytes) -> str:
    """Decompress gzipped SVG data if needed and decode to UTF-8 text."""
    if raw.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                data = gz.read(MAX_SVG_BYTES + 1)
        except OSError as exc:
            raise SvgRenderError(f"Komprimierte SVGZ-Datei ist beschädigt: {exc}") from exc
        if len(data) > MAX_SVG_BYTES:
            raise SvgRenderError("SVGZ-Datei überschreitet die maximal erlaubte Größe.")
        raw = data
    elif len(raw) > MAX_SVG_BYTES:
        raise SvgRenderError("SVG-Datei überschreitet die maximal erlaubte Größe.")

    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SvgRenderError(f"SVG-Datei ist kein gültiges UTF-8: {exc}") from exc


def read_svg_text(path: Path) -> str:
    """Read an .svg or .svgz file from disk and return its XML text."""
    raw = path.read_bytes()
    return _decode_svg_bytes(raw)


def _parse_svg_length(raw: str | None) -> float | None:
    if not raw:
        return None
    match = _NUMERIC_LENGTH_RE.match(raw)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    if value <= 0 or unit == "%":
        return None
    return value


def _extract_svg_dimensions(svg_text: str) -> tuple[float, float] | None:
    """Extract intrinsic (width, height) from the root <svg> element's viewBox or attributes."""
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return None

    tag_name = root.tag.rsplit("}", 1)[-1].lower()
    if tag_name != "svg":
        return None

    width = _parse_svg_length(root.attrib.get("width"))
    height = _parse_svg_length(root.attrib.get("height"))
    if width is not None and height is not None:
        return (width, height)

    view_box = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if view_box:
        parts = [p for p in re.split(r"[\s,]+", view_box.strip()) if p]
        if len(parts) == 4:
            try:
                vb_w = float(parts[2])
                vb_h = float(parts[3])
            except ValueError:
                vb_w = vb_h = 0.0
            if vb_w > 0 and vb_h > 0:
                return (vb_w, vb_h)

    return None


def _compute_target_size(
    intrinsic: tuple[float, float] | None,
    max_size: int,
) -> tuple[int, int]:
    """Scale intrinsic dimensions to max_size on the longest side, preserving aspect ratio."""
    clamped_max = max(1, int(max_size))
    if intrinsic is None:
        return (clamped_max, clamped_max)
    src_w, src_h = intrinsic
    if src_w <= 0 or src_h <= 0:
        return (clamped_max, clamped_max)
    if src_w >= src_h:
        target_w = clamped_max
        target_h = max(1, round(clamped_max * (src_h / src_w)))
    else:
        target_h = clamped_max
        target_w = max(1, round(clamped_max * (src_w / src_h)))
    return (target_w, target_h)


def _format_css_color(color: tuple[int, int, int, int]) -> str:
    r, g, b, a = color
    if a >= 255:
        return f"#{r:02X}{g:02X}{b:02X}"
    return f"rgba({r}, {g}, {b}, {a / 255.0:.4f})"


def _apply_monochrome_tint(image: Image.Image, color: tuple[int, int, int, int]) -> Image.Image:
    """Recolor all visible pixels to the target RGBA color while preserving anti-aliased alpha."""
    rgba = image.convert("RGBA")
    r, g, b, a = color
    alpha = rgba.getchannel("A")
    if a < 255:
        alpha = ImageChops.multiply(alpha, Image.new("L", rgba.size, a))
    tinted = Image.new("RGBA", rgba.size, (r, g, b, 255))
    tinted.putalpha(alpha)
    return tinted


def _render_with_resvg(
    svg_text: str,
    target_width: int,
    target_height: int,
) -> Image.Image:
    """Rasterize SVG markup using resvg-py."""
    import resvg_py

    png_bytes = resvg_py.svg_to_bytes(
        svg_string=svg_text,
        width=target_width,
        height=target_height,
    )
    with Image.open(io.BytesIO(png_bytes)) as rendered:
        return rendered.convert("RGBA")


def _render_with_qtsvg(
    svg_text: str,
    target_width: int,
    target_height: int,
) -> Image.Image:
    """Fallback SVG rasterizer using PySide6.QtSvg.QSvgRenderer."""
    from PySide6.QtCore import QByteArray, QCoreApplication, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    if QCoreApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        QGuiApplication([])

    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    if not renderer.isValid():
        raise SvgRenderError("QtSvg konnte die SVG-Datei nicht parsen.")

    qimage = QImage(target_width, target_height, QImage.Format.Format_RGBA8888)
    qimage.fill(Qt.GlobalColor.transparent)

    painter = QPainter(qimage)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter, QRectF(0.0, 0.0, float(target_width), float(target_height)))
    finally:
        painter.end()

    ptr = qimage.constBits()
    raw = bytes(ptr)[: qimage.sizeInBytes()]
    return Image.frombytes(
        "RGBA",
        (qimage.width(), qimage.height()),
        raw,
        "raw",
        "RGBA",
        qimage.bytesPerLine(),
    )


def render_svg_to_image(
    svg_text: str,
    max_size: int = DEFAULT_SVG_RENDER_SIZE,
    color: tuple[int, int, int, int] | None = None,
) -> Image.Image:
    """Rasterize SVG XML text to a high-resolution RGBA Pillow image.

    Uses resvg-py as the primary renderer and falls back to PySide6.QtSvg if
    resvg-py is unavailable or fails. When ``color`` is provided, ``currentColor``
    references are replaced directly; if the SVG contains no ``currentColor``,
    a monochrome tint preserving alpha is applied instead.
    """
    cleaned = svg_text.lstrip("\ufeff").strip()
    if not cleaned or not is_svg_markup(cleaned):
        raise SvgRenderError("Ungültige oder leere SVG-Daten.")
    if _ENTITY_DECL_RE.search(cleaned):
        raise SvgRenderError("SVG-Dateien mit XML-ENTITY-Deklarationen werden nicht unterstützt.")

    has_current_color = _CURRENT_COLOR_RE.search(cleaned) is not None
    effective_svg = cleaned
    needs_post_tint = False

    if color is not None:
        if has_current_color:
            effective_svg = _CURRENT_COLOR_RE.sub(_format_css_color(color), cleaned)
        else:
            needs_post_tint = True

    intrinsic = _extract_svg_dimensions(effective_svg)
    target_w, target_h = _compute_target_size(intrinsic, max_size)

    errors: list[str] = []
    rendered: Image.Image | None = None

    try:
        rendered = _render_with_resvg(effective_svg, target_w, target_h)
    except Exception as exc:
        errors.append(f"resvg: {exc}")

    if rendered is None:
        try:
            rendered = _render_with_qtsvg(effective_svg, target_w, target_h)
        except Exception as exc:
            errors.append(f"QtSvg: {exc}")

    if rendered is None:
        detail = "; ".join(errors) if errors else "Kein SVG-Renderer verfügbar."
        raise SvgRenderError(f"SVG konnte nicht gerendert werden ({detail}).")

    if needs_post_tint and color is not None:
        rendered = _apply_monochrome_tint(rendered, color)

    return rendered


def load_svg_file(
    path: Path,
    max_size: int = DEFAULT_SVG_RENDER_SIZE,
    color: tuple[int, int, int, int] | None = None,
) -> Image.Image:
    """Load and rasterize an .svg or .svgz file into a Pillow RGBA image."""
    svg_text = read_svg_text(path)
    return render_svg_to_image(svg_text, max_size=max_size, color=color)


def load_image_file(
    path: Path,
    svg_color: tuple[int, int, int, int] | None = None,
    svg_max_size: int = DEFAULT_SVG_RENDER_SIZE,
) -> Image.Image:
    """Load any supported raster or SVG/SVGZ image file as an RGBA Pillow image."""
    if is_svg_path(path):
        return load_svg_file(path, max_size=svg_max_size, color=svg_color)
    with Image.open(path) as loaded:
        return ImageOps.exif_transpose(loaded).convert("RGBA")
