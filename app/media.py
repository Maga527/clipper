"""Тонкие обёртки над ffmpeg/ffprobe через subprocess. Без shell=True."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

# Не открывать лишнее окно консоли на Windows.
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class MediaError(RuntimeError):
    """Ошибка ffmpeg/ffprobe, которую можно показать пользователю."""


def ensure_media_tools() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if not missing:
        return
    tools = " и ".join(missing)
    raise RuntimeError(
        f"Не найдены {tools} в PATH. Установите FFmpeg для Windows, добавьте папку bin в PATH "
        "и перезапустите приложение. Инструкция: README.md, раздел «Установка FFmpeg»."
    )


def _run(args: list[str], timeout: int = 120) -> str:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MediaError(f"Не найден исполняемый файл {args[0]}. Проверьте PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"{Path(args[0]).name} не ответил за {timeout} секунд.") from exc

    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "без вывода").strip()
        if len(details) > 1800:
            details = "…" + details[-1800:]
        raise MediaError(f"{Path(args[0]).name} завершился с ошибкой:\n{details}")
    return completed.stdout


def _fps(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        result = float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0
    return round(result, 3) if 0 < result < 1000 else 0.0


def probe(path: Path) -> dict[str, Any]:
    """Возвращает нормализованные метаданные первого видео- и аудиопотока."""
    if not path.is_file():
        raise MediaError("Исходный файл не найден на диске.")
    raw = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout=120,
    )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MediaError("ffprobe вернул некорректный JSON.") from exc

    streams = payload.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    if video is None:
        raise MediaError("В файле не найден видеопоток. Похоже, это аудио или повреждённый файл.")

    fmt = payload.get("format") or {}
    duration_raw = fmt.get("duration") or video.get("duration") or 0
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise MediaError("Не удалось определить длительность видео. Файл повреждён или ещё пишется.")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        raise MediaError("Не удалось определить разрешение видео.")

    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": _fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name"),
        "audio_codec": (audio or {}).get("codec_name"),
        "format_name": fmt.get("format_name"),
        "bit_rate": int(fmt.get("bit_rate") or 0),
    }
