"""Точка входа для PyInstaller: статика из _MEIPASS, data/ и ffmpeg рядом с .exe."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _apply_frozen_paths() -> None:
    """Для собранного .exe: статика из _MEIPASS, data/ и ffmpeg рядом с exe."""
    if not getattr(sys, "frozen", False):
        return
    base = Path(sys.executable).parent
    os.environ.setdefault("CLIPPER_DATA_DIR", str(base / "data"))
    os.environ.setdefault("CLIPPER_STATIC_DIR", str(Path(sys._MEIPASS) / "app" / "static"))
    # ffmpeg/ffprobe рядом с .exe должны находиться без системного PATH.
    os.environ["PATH"] = f"{base}{os.pathsep}{os.environ.get('PATH', '')}"


_apply_frozen_paths()

import threading
import webbrowser

import uvicorn

from app.main import app

URL = "http://127.0.0.1:8000"


def _open_browser() -> None:
    webbrowser.open(URL)


if __name__ == "__main__":
    timer = threading.Timer(1.5, _open_browser)
    timer.daemon = True
    timer.start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
