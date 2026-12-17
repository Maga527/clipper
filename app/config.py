"""Настройки приложения. Все пути строятся через pathlib."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("CLIPPER_DATA_DIR", BASE_DIR / "data")).expanduser().resolve()

UPLOADS_DIR = DATA_DIR / "uploads"
CLIPS_DIR = DATA_DIR / "clips"
THUMBS_DIR = DATA_DIR / "thumbs"
DB_PATH = DATA_DIR / "clipper.db"

STATIC_DIR = Path(os.getenv("CLIPPER_STATIC_DIR", str(BASE_DIR / "app" / "static"))).resolve()
INDEX_FILE = STATIC_DIR / "index.html"

ALLOWED_VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".flv", ".wmv"}
)

# 20 ГиБ: с запасом для шестичасового видео, но защищает диск от случайного мусора.
MAX_UPLOAD_BYTES = int(os.getenv("CLIPPER_MAX_UPLOAD_BYTES", 20 * 1024**3))

# Пригодится на этапе 3.
HOT_SCORE_THRESHOLD = int(os.getenv("CLIPPER_HOT_SCORE_THRESHOLD", "70"))

# Границы клипов в секундах: короче 15 — обрубок, длиннее 60 — уже не Shorts.
TARGET_CLIP_SECONDS = float(os.getenv("CLIPPER_TARGET_CLIP_SECONDS", "30"))
MIN_CLIP_SECONDS = float(os.getenv("CLIPPER_MIN_CLIP_SECONDS", "15"))
MAX_CLIP_SECONDS = float(os.getenv("CLIPPER_MAX_CLIP_SECONDS", "60"))



def ensure_dirs() -> None:
    for directory in (UPLOADS_DIR, CLIPS_DIR, THUMBS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
