from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from src.core import svg_loader
from src.core.svg_loader import (
    SvgRenderError,
    is_svg_markup,
    is_svg_path,
    load_image_file,
    load_svg_file,
    render_svg_to_image,
)

SIMPLE_SQUARE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    '<rect x="10" y="10" width="80" height="80" fill="#2563EB"/>'
    "</svg>"
)

WIDE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">'
    '<rect width="200" height="100" fill="#10B981"/>'
    "</svg>"
)

CURRENT_COLOR_MULTICOLOR_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    '<rect x="0" y="0" width="50" height="100" fill="currentColor"/>'
    '<rect x="50" y="0" width="50" height="100" fill="#0000FF"/>'
    "</svg>"
)


def test_is_svg_path_and_markup() -> None:
    assert is_svg_path(Path("logo.svg"))
    assert is_svg_path(Path("LOGO.SVGZ"))
    assert not is_svg_path(Path("logo.png"))

    assert is_svg_markup(SIMPLE_SQUARE_SVG)
    assert is_svg_markup('<?xml version="1.0"?><svg viewBox="0 0 10 10"></svg>')
    assert not is_svg_markup("plain text without svg")
    assert not is_svg_markup("<div>hello</div>")


def test_render_svg_preserves_aspect_ratio_and_transparency() -> None:
    wide = render_svg_to_image(WIDE_SVG, max_size=512)
    assert wide.size == (512, 256)
    assert wide.mode == "RGBA"
    assert wide.getpixel((256, 128))[:3] == (16, 185, 129)

    square = render_svg_to_image(SIMPLE_SQUARE_SVG, max_size=256)
    assert square.size == (256, 256)
    assert square.getpixel((2, 2))[3] == 0
    assert square.getpixel((128, 128))[:3] == (37, 99, 235)


def test_render_svg_color_override_current_color_preserves_other_colors() -> None:
    rendered = render_svg_to_image(
        CURRENT_COLOR_MULTICOLOR_SVG,
        max_size=100,
        color=(255, 0, 0, 255),
    )
    # Left half used currentColor -> becomes red
    assert rendered.getpixel((25, 50))[:3] == (255, 0, 0)
    # Right half had explicit #0000FF -> stays blue
    assert rendered.getpixel((75, 50))[:3] == (0, 0, 255)


def test_render_svg_color_override_falls_back_to_monochrome_tint() -> None:
    rendered = render_svg_to_image(
        SIMPLE_SQUARE_SVG,
        max_size=100,
        color=(255, 255, 255, 255),
    )
    # Outer margin stays transparent
    assert rendered.getpixel((2, 2))[3] == 0
    # Inner rectangle is tinted white
    assert rendered.getpixel((50, 50)) == (255, 255, 255, 255)


def test_render_svg_falls_back_to_qtsvg_when_resvg_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated resvg failure")

    monkeypatch.setattr(svg_loader, "_render_with_resvg", _boom)

    rendered = render_svg_to_image(SIMPLE_SQUARE_SVG, max_size=128)
    assert rendered.size == (128, 128)
    assert rendered.getpixel((2, 2))[3] == 0
    r, g, b, a = rendered.getpixel((64, 64))
    assert a == 255
    assert b > 200 and r < 80


def test_load_svg_and_svgz_files(tmp_path: Path) -> None:
    svg_path = tmp_path / "icon.svg"
    svg_path.write_text(SIMPLE_SQUARE_SVG, encoding="utf-8")

    svgz_path = tmp_path / "icon.svgz"
    svgz_path.write_bytes(gzip.compress(SIMPLE_SQUARE_SVG.encode("utf-8")))

    img_svg = load_svg_file(svg_path, max_size=256)
    img_svgz = load_image_file(svgz_path, svg_max_size=256)
    assert img_svg.size == (256, 256)
    assert img_svgz.size == (256, 256)
    assert img_svgz.getpixel((128, 128))[:3] == (37, 99, 235)


def test_invalid_svg_and_entity_declaration_raise_error(tmp_path: Path) -> None:
    with pytest.raises(SvgRenderError):
        render_svg_to_image("not an svg")

    xxe_svg = (
        '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
    )
    with pytest.raises(SvgRenderError):
        render_svg_to_image(xxe_svg)

    bad_svgz = tmp_path / "broken.svgz"
    bad_svgz.write_bytes(b"\x1f\x8bnot-valid-gzip")
    with pytest.raises(SvgRenderError):
        load_svg_file(bad_svgz)
