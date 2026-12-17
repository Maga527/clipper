"""Субтитры: генерация SRT из сегментов, вжигание (hard-sub) через ffmpeg."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .media import MediaError, _run


def srt_time(seconds: float) -> str:
    """SRT-формат HH:MM:SS,mmm."""
    if seconds < 0:
        seconds = 0.0
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        ms = 0
        seconds = int(seconds) + 1
    else:
        seconds = int(seconds)
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(segments: list[dict[str, Any]]) -> str:
    """Сегменты с key/start/end/text → текст .srt (CP1252-совместимые символы только,
    кириллица — SRT utf-8, ffmpeg ass/subtitles поддерживает)."""
    lines: list[str] = []
    for index, seg in enumerate(segments, start=1):
        start, end = float(seg["start"]), float(seg["end"])
        if end - start < 0.4:
            end = start + 0.4
        lines.append(str(index))
        lines.append(f"{srt_time(start)} --> {srt_time(end)}")
        text = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        lines.append(text or " ")
        lines.append("")
    return "\n".join(lines)


def write_srt(text: str, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8-sig"))  # BOM — ffmpeg/subtitles надёжнее читает utf-8
    return target


def burn_subtitles(
    video: Path,
    srt_path: Path,
    out_path: Path,
    font_name: str | None = None,
) -> Path:
    """Вжигание SRT в кадр. Кириллица — Windows: Segoe UI, Linux fallback DejaVu."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    font = font_name or (
        "Segoe UI" if Path("/c/windows").exists() or __import__("os").name == "nt" else "DejaVu Sans"
    )
    font_file = font.replace(" ", "\\ ")
    vf = (
        f"subtitles='{srt_path.as_posix()}':"
        f"force_style='FontName={font_file},FontSize=20,Bold=1,Outline=1,MarginV=46'"
    )
    args = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(out_path),
    ]
    try:
        _run(args, timeout=3600)
    except MediaError:
        # Некоторые build'ы ffmpeg не хотят subtitles-фильтр с кавычками: пробуем без force_style.
        vf = f"subtitles='{srt_path.as_posix()}'"
        args[8] = vf
        try:
            _run(args, timeout=3600)
        except MediaError as exc2:
            raise MediaError(
                "Не удалось вжечь субтитры (ffmpeg subtitles). "
                "Попробуйте переупаковать .srt или проверить ffmpeg-сборку. "
                f"Детали: {exc2}"
            ) from exc2
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise MediaError("Вжигание завершилось, но выходной файл пуст.")
    return out_path


def _split_long(text: str, max_len: int = 42) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current: list[str] = []
    for w in words:
        if current and len(" ".join(current)) + 1 + len(w) > max_len:
            lines.append(" ".join(current))
            current = [w]
        else:
            current.append(w)
    if current:
        lines.append(" ".join(current))
    return lines


def segments_to_srt_lines(
    segments: list[dict[str, Any]],
    max_line_len: int = 42,
) -> list[dict[str, Any]]:
    """Разбивка сегментов на читаемые строки (≤2 строки по max_line_len)."""
    result: list[dict[str, Any]] = []
    for seg in segments:
        text = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        result.append(
            {
                "start": seg["start"],
                "end": seg["end"],
                "text": text,
                "lines": _split_long(text, max_line_len),
            }
        )
    return result
