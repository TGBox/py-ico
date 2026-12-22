from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from src.cli import run_cli
from src.core.processor import IconConfig, process_master_image
from src.core.recolor import RecolorRule, recolor_regions

RED = (220, 30, 30)
GREEN = (20, 180, 90)
BLUE = (30, 60, 220)
WHITE = (255, 255, 255)


def _two_red_squares() -> Image.Image:
    img = Image.new("RGBA", (100, 60), (*WHITE, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 40, 50), fill=(*RED, 255))
    draw.rectangle((60, 10, 90, 50), fill=(*RED, 255))
    return img


def test_contiguous_rule_recolors_only_the_picked_region() -> None:
    rule = RecolorRule(RED, BLUE, contiguous=True, seed=(0.25, 0.5))
    result = recolor_regions(_two_red_squares(), [rule])
    assert result.getpixel((25, 30)) == (*BLUE, 255)
    assert result.getpixel((10, 10)) == (*BLUE, 255)
    assert result.getpixel((75, 30)) == (*RED, 255)
    assert result.getpixel((50, 30)) == (*WHITE, 255)


def test_global_rule_recolors_every_region() -> None:
    result = recolor_regions(_two_red_squares(), [RecolorRule(RED, BLUE)])
    assert result.getpixel((25, 30)) == (*BLUE, 255)
    assert result.getpixel((75, 30)) == (*BLUE, 255)
    assert result.getpixel((50, 30)) == (*WHITE, 255)


def test_contiguous_region_follows_concave_shapes() -> None:
    img = Image.new("RGBA", (60, 60), (*WHITE, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((5, 5, 54, 54), fill=(*RED, 255))
    draw.rectangle((15, 15, 44, 54), fill=(*WHITE, 255))
    rule = RecolorRule(RED, BLUE, contiguous=True, seed=(10 / 60, 50 / 60))
    result = recolor_regions(img, [rule])
    assert result.getpixel((50, 50)) == (*BLUE, 255)
    assert result.getpixel((30, 30)) == (*WHITE, 255)


@pytest.mark.parametrize("background", [WHITE, (0, 0, 0), GREEN])
def test_antialiased_edges_match_a_natively_drawn_shape(background: tuple[int, int, int]) -> None:
    def draw_circle(color: tuple[int, int, int]) -> Image.Image:
        big = Image.new("RGB", (400, 400), background)
        ImageDraw.Draw(big).ellipse((60, 60, 340, 340), fill=color)
        return big.resize((100, 100), Image.Resampling.BOX).convert("RGBA")

    result = recolor_regions(draw_circle(RED), [RecolorRule(RED, BLUE)])
    expected = draw_circle(BLUE)
    worst = max(
        abs(got - want) for got, want in zip(result.tobytes(), expected.tobytes(), strict=True)
    )
    assert worst <= 40


def test_shading_and_alpha_are_preserved() -> None:
    img = Image.new("RGBA", (20, 20), (100, 100, 100, 128))
    img.putpixel((5, 5), (110, 110, 110, 64))
    result = recolor_regions(img, [RecolorRule((100, 100, 100), (50, 150, 100))])
    assert result.getpixel((0, 0)) == (50, 150, 100, 128)
    assert result.getpixel((5, 5)) == (60, 160, 110, 64)


def test_swapping_two_colors_uses_the_original_colors() -> None:
    img = Image.new("RGBA", (40, 20), (*RED, 255))
    ImageDraw.Draw(img).rectangle((20, 0, 39, 19), fill=(*BLUE, 255))
    result = recolor_regions(img, [RecolorRule(RED, BLUE), RecolorRule(BLUE, RED)])
    assert result.getpixel((5, 10)) == (*BLUE, 255)
    assert result.getpixel((35, 10)) == (*RED, 255)


def test_background_removal_still_matches_original_colors() -> None:
    config = IconConfig(
        bg_removal_mode="color",
        bg_target_color=WHITE,
        recolor_rules=(RecolorRule(RED, WHITE),),
        padding_percent=0,
        auto_trim=False,
        crop_mode="fill",
    )
    img = Image.new("RGBA", (60, 60), (*WHITE, 255))
    ImageDraw.Draw(img).rectangle((15, 15, 44, 44), fill=(*RED, 255))
    master = process_master_image(img, config, master_size=60)
    assert master.getpixel((30, 30)) == (*WHITE, 255)
    assert master.getpixel((2, 2))[3] == 0


def test_cli_recolor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "in.png"
    target = tmp_path / "out.ico"
    Image.new("RGB", (64, 64), RED).save(source)
    args = [str(source), "-o", str(target), "--padding", "0", "--sizes", "64"]

    assert run_cli([*args, "--recolor", "#DC1E1E=#1E3CDC"]) == 0
    with Image.open(target) as ico:
        assert ico.convert("RGB").getpixel((32, 32)) == BLUE

    assert run_cli([*args, "--recolor", "#DC1E1E"]) == 1
    assert "#ALT=#NEU" in capsys.readouterr().err
