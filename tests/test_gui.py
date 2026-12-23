from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PIL import Image, ImageDraw

from src.build import build_pyinstaller_args
from src.core.processor import PRESET_FAVICON

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    existing = QtWidgets.QApplication.instance()
    if isinstance(existing, QtWidgets.QApplication):
        return existing
    return QtWidgets.QApplication([])


def test_pil_qimage_roundtrip() -> None:
    from src.gui.widgets import pil_to_qimage, qimage_to_pil

    src = Image.new("RGBA", (32, 24), (12, 128, 250, 200))
    qimg = pil_to_qimage(src)
    restored = qimage_to_pil(qimg)
    assert restored.size == (32, 24)
    assert restored.getpixel((10, 10)) == (12, 128, 250, 200)


def test_main_window_load_configure_and_export(qt_app: QApplication, tmp_path: Path) -> None:
    from src.gui.main_window import MainWindow

    window = MainWindow()
    try:
        sample = Image.new("RGBA", (160, 160), (255, 255, 255, 255))
        draw = ImageDraw.Draw(sample)
        draw.rectangle((40, 40, 120, 120), fill=(16, 185, 129, 255))

        window.load_image(sample, source_name="sample.png")
        assert window._action_export.isEnabled()
        assert window._btn_export_cta.isEnabled()
        assert window._btn_export_toolbar.isEnabled()
        assert window._btn_export_cta.objectName() == "primaryExportButton"

        # Select corners bg removal, squircle shape, backplate, stroke, and favicon preset
        window._combo_bg_mode.setCurrentIndex(window._combo_bg_mode.findData("corners"))
        window._combo_shape.setCurrentIndex(window._combo_shape.findData("squircle"))
        window._check_backplate.setChecked(True)
        window._check_stroke.setChecked(True)
        window._combo_preset.setCurrentIndex(window._combo_preset.findData("favicon"))
        window._update_preview_now()

        cfg = window.build_config()
        assert cfg.bg_removal_mode == "corners"
        assert cfg.shape_mask == "squircle"
        assert cfg.backplate_enabled is True
        assert cfg.stroke_enabled is True
        assert cfg.sizes == PRESET_FAVICON

        out_ico = tmp_path / "gui_export.ico"
        window.export_to_path(out_ico)
        assert out_ico.is_file()

        with Image.open(out_ico) as ico:
            assert sorted(ico.info.get("sizes", set())) == [(s, s) for s in PRESET_FAVICON]
    finally:
        window.close()


def test_bottom_preview_tiles_render_and_update_live(qt_app: QApplication) -> None:
    from src.gui.main_window import MainWindow

    window = MainWindow()
    try:
        window.show()
        qt_app.processEvents()

        # Sidebar has no scroll area
        assert window.findChild(QtWidgets.QScrollArea) is None

        sample = Image.new("RGBA", (128, 128), (16, 185, 129, 255))
        window.load_image(sample, source_name="solid.png")
        qt_app.processEvents()

        tile_64 = window._context_bar._tiles[64]
        grabbed = tile_64._preview_box.grab().toImage()
        center_color = grabbed.pixelColor(grabbed.width() // 2, grabbed.height() // 2)
        assert center_color.green() > 150
        assert center_color.red() < 50

        # Enable bright red backplate and verify live update in the preview bar
        window._backplate_color = (220, 38, 38, 255)
        window._slider_padding.setValue(30)
        window._check_backplate.setChecked(True)
        window._update_preview_now()
        qt_app.processEvents()

        updated = tile_64._preview_box.grab().toImage()
        edge_color = updated.pixelColor(10, 10)
        assert edge_color.red() > 180
        assert edge_color.green() < 70
    finally:
        window.close()


def test_build_pyinstaller_args_uses_onefile_and_app_icon() -> None:
    args = build_pyinstaller_args()
    assert "--onefile" in args
    assert "--windowed" in args
    assert "--hidden-import=PySide6.QtSvg" in args
    assert "--hidden-import=resvg_py" in args
    assert any(a.startswith("--icon=") and a.endswith("py-ico.ico") for a in args)
    assert any(a.startswith("--add-data=") and "assets" in a for a in args)


def test_main_window_svg_file_color_override_and_clipboard(
    qt_app: QApplication, tmp_path: Path
) -> None:
    from src.gui.main_window import MainWindow
    from src.gui.widgets import SUPPORTED_IMAGE_SUFFIXES

    assert ".svg" in SUPPORTED_IMAGE_SUFFIXES
    assert ".svgz" in SUPPORTED_IMAGE_SUFFIXES

    svg_text = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect x="8" y="8" width="48" height="48" fill="currentColor"/>'
        "</svg>"
    )
    svg_path = tmp_path / "icon.svg"
    svg_path.write_text(svg_text, encoding="utf-8")

    window = MainWindow()
    try:
        # Initially hidden when no SVG is loaded
        assert not window._style_form.isRowVisible(window._svg_color_container)

        assert window.load_file(svg_path) is True
        assert window._style_form.isRowVisible(window._svg_color_container)
        assert "SVG →" in window._image_info_label.text()

        # Recolor SVG to bright green
        window._svg_color = (0, 220, 0, 255)
        window._check_svg_color.setChecked(True)
        assert window._source_image is not None
        r, g, b, a = window._source_image.getpixel((512, 512))
        assert a == 255 and g > 200 and r < 30 and b < 30

        out_ico = tmp_path / "svg_gui.ico"
        window.export_to_path(out_ico)
        assert out_ico.is_file()

        # Loading a raster image hides the SVG color row again
        raster = Image.new("RGBA", (64, 64), (10, 20, 30, 255))
        window.load_image(raster, source_name="raster.png")
        assert not window._style_form.isRowVisible(window._svg_color_container)

        # Pasting SVG markup from clipboard loads it as SVG
        qt_app.clipboard().setText(svg_text)
        assert window.paste_from_clipboard() is True
        assert window._style_form.isRowVisible(window._svg_color_container)
    finally:
        window.close()


def test_recolor_region_by_clicking(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QColor
    from PySide6.QtTest import QTest

    from src.gui.main_window import MainWindow

    chosen = QColor(30, 60, 220)
    monkeypatch.setattr(QtWidgets.QColorDialog, "getColor", lambda *args, **kwargs: chosen)

    # Larger than the preview, so the export has to map the picked point to full resolution
    sample = Image.new("RGBA", (2000, 2000), (255, 255, 255, 255))
    draw = ImageDraw.Draw(sample)
    draw.rectangle((200, 200, 800, 1800), fill=(220, 30, 30, 255))
    draw.rectangle((1200, 200, 1800, 1800), fill=(220, 30, 30, 255))

    window = MainWindow()

    def click_region(rel_x: float, rel_y: float) -> None:
        window._btn_recolor_pick.click()
        window._update_preview_now()
        window._canvas.grab()
        rect = window._canvas._image_rect
        pos = QPoint(
            rect.x() + int(rel_x * rect.width()),
            rect.y() + int(rel_y * rect.height()),
        )
        QTest.mouseClick(window._canvas, Qt.MouseButton.LeftButton, pos=pos)

    def export_colors() -> tuple[tuple[int, ...], tuple[int, ...]]:
        out = tmp_path / "recolor.ico"
        window.export_to_path(out)
        with Image.open(out) as ico:
            rgb = ico.convert("RGB")
        return rgb.getpixel((64, 128)), rgb.getpixel((192, 128))

    try:
        window.show()
        window.load_image(sample)
        window._slider_padding.setValue(0)

        click_region(0.25, 0.5)
        assert len(window._recolor_rules) == 1
        assert not window._btn_recolor_pick.isChecked()
        assert window._combo_bg_mode.currentData() == "none"
        assert export_colors() == ((30, 60, 220), (220, 30, 30))

        # Clicking the same region again edits it instead of adding a second entry
        chosen = QColor(20, 180, 90)
        click_region(0.3, 0.6)
        assert len(window._recolor_rules) == 1
        assert export_colors() == ((20, 180, 90), (220, 30, 30))

        window._check_recolor_contiguous.setChecked(False)
        assert export_colors() == ((20, 180, 90), (20, 180, 90))

        window._btn_recolor_remove.click()
        assert export_colors() == ((220, 30, 30), (220, 30, 30))

        # Both pick modes exclude each other, and a new image starts without rules
        window._btn_recolor_pick.click()
        window._action_pipette.setChecked(True)
        assert not window._btn_recolor_pick.isChecked()
        assert window._canvas._pipette_active
        click_region(0.25, 0.5)
        window.load_image(sample)
        assert window._recolor_rules == []
    finally:
        window.close()


def test_app_icon_loading_and_fallbacks(
    qt_app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtGui import QIcon, QPixmap

    from src.gui import main_window

    icon_path = Path(__file__).resolve().parents[1] / "assets" / "py-ico.ico"
    assert icon_path.is_file()

    window = main_window.MainWindow()
    try:
        assert not window.windowIcon().isNull()
        assert len(window.windowIcon().availableSizes()) > 0
    finally:
        window.close()

    loaded = main_window.load_app_icon(icon_path)
    assert not loaded.isNull()
    assert len(loaded.availableSizes()) > 0

    # Fall back to Pillow when QIcon(path) reports non-null with no available sizes
    monkeypatch.setattr(main_window, "QIcon", _make_no_size_file_qicon(QIcon))
    fallback = main_window.load_app_icon(icon_path)
    assert not fallback.isNull()
    assert len(fallback.availableSizes()) > 0

    # Fall back to QFileIconProvider on frozen Windows builds without an external .ico file
    pixmap = QPixmap(16, 16)
    pixmap.fill()
    provider_icon = QIcon(pixmap)

    class _FakeIconProvider:
        def icon(self, _info: object) -> QIcon:
            return provider_icon

    monkeypatch.setattr(main_window, "get_app_icon_path", lambda: None)
    monkeypatch.setattr(main_window.sys, "platform", "win32")
    monkeypatch.setattr(main_window.sys, "frozen", True, raising=False)
    monkeypatch.setattr(main_window, "QFileIconProvider", _FakeIconProvider)

    exe_icon = main_window.load_app_icon()
    assert not exe_icon.isNull()
    assert len(exe_icon.availableSizes()) > 0


def _make_no_size_file_qicon(real_qicon: type) -> type:
    class _EmptySizesIcon:
        def isNull(self) -> bool:
            return False

        def availableSizes(self) -> list[object]:
            return []

    class _StubIcon:
        def __new__(cls, *args: object) -> object:
            if len(args) == 1 and isinstance(args[0], str):
                return _EmptySizesIcon()
            return real_qicon(*args)

    return _StubIcon


def test_pyico_spec_bundles_app_icon() -> None:
    spec_text = (Path(__file__).resolve().parents[1] / "pyIco.spec").read_text(encoding="utf-8")
    assert "assets/py-ico.ico" in spec_text
    assert "datas=[('assets/py-ico.ico', 'assets')]" in spec_text
