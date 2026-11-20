from __future__ import annotations

import os
import sys
from pathlib import Path

import PyInstaller.__main__


def build_pyinstaller_args(project_root: Path | None = None) -> list[str]:
    """Construct the PyInstaller CLI arguments for building the single-file py-ico executable."""
    root = project_root or Path(__file__).resolve().parents[1]
    icon_path = root / "assets" / "py-ico.ico"
    entry_point = root / "src" / "main.py"
    spec_dir = root / "build"

    args = [
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--hidden-import=src.gui.app",
        "--hidden-import=PySide6.QtSvg",
        "--hidden-import=resvg_py",
        "--collect-binaries=resvg_py",
        "--name=py-ico",
        f"--specpath={spec_dir}",
    ]
    if icon_path.is_file():
        args.append(f"--icon={icon_path}")
        args.append(f"--add-data={icon_path}{os.pathsep}assets")
    args.append(str(entry_point))
    return args


def main() -> None:
    """Build the standalone py-ico executable with PyInstaller."""
    args = sys.argv[1:] if len(sys.argv) > 1 else build_pyinstaller_args()
    PyInstaller.__main__.run(args)


if __name__ == "__main__":
    main()
