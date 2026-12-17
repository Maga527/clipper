"""Реклама: склейка рекламного ролика с клипом (начало/середина/конец)."""

from __future__ import annotations

from pathlib import Path

from .media import MediaError, _run


def _pad_audio_filter() -> str:
    """Растягиваем тишину, если один из роликов молчит дольше."""
    return "apad=whole_dur=1"


def _reconform(video: Path, workdir: Path, tag: str) -> tuple[Path, float] | None:
    """Если есть реклама — приводим к общему 1080x1920 9:16 и возвращаем нормализованный файл.
    Если ролики уже совпадают по параметрам — None (склейка конкатом без перекодирования
    невозможна; всегда перекодируем для честной склейки)."""
    import json
    probe = _run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
         "-select_streams", "v:0", str(video)],
        timeout=60,
    )
    try:
        payload = json.loads(probe)
    except json.JSONDecodeError:
        payload = {"streams": []}
    streams = payload.get("streams") or []
    if not streams:
        return None
    width = int(streams[0].get("width") or 0)
    height = int(streams[0].get("height") or 0)
    if width == 1080 and height == 1920:
        return None
    target = workdir / f"{tag}_norm.mp4"
    aspect = width / height if height else 9 / 16
    if aspect > 9 / 16:
        vfilter = "crop=ih*9/16:ih,scale=1080:1920,setsar=1"
    else:
        vfilter = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(video),
            "-vf", vfilter,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            str(target),
        ],
        timeout=3600,
    )
    return target


def concat_with_ad(
    clip: Path,
    ad: Path,
    position: str,
    at_second: float | None,
    out_path: Path,
    workdir: Path,
) -> Path:
    """Склейка clip + ad. position: 'start' | 'middle' | 'end'.
    at_second — секунда внутри клипа, куда вставляем рекламу (только для middle)."""
    position = position if position in ("start", "middle", "end") else "end"
    workdir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if position in ("start", "end"):
        first, second = (ad, clip) if position == "start" else (clip, ad)
    else:
        first, second = _split_by_time(clip, ad, at_second, workdir)

    tmp_concat = workdir / "concat.mp4"
    _concat(first, second, tmp_concat, workdir)
    if not tmp_concat.is_file() or tmp_concat.stat().st_size == 0:
        raise MediaError("Склейка завершилась, но итоговый файл пуст.")
    # Переносим в конечное место.
    import shutil

    shutil.replace(tmp_concat, out_path)
    return out_path


def _split_by_time(clip: Path, ad: Path, at_second: float | None, workdir: Path) -> tuple[Path, Path]:
    """Режем клип на [0..at] и [at..end], реклама вставляется в стык."""
    from .media import probe

    info = probe(clip)
    total = info["duration"]
    at = 0.0 if at_second is None else max(0.0, min(float(at_second), total - 0.05))
    part1 = workdir / "part1.mp4"
    part2 = workdir / "part2.mp4"
    _run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(clip), "-t", f"{at:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-c:a", "aac", "-b:a", "128k", str(part1)],
        timeout=3600,
    )
    # Вторая часть: от at до конца.
    part2 = workdir / "part2_raw.mp4"
    _run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{at:.3f}", "-i", str(clip),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-c:a", "aac", "-b:a", "128k", str(part2)],
        timeout=3600,
    )
    # part2 должен следовать за part1 + ad => возвращаем (part1+ad, part2) через concat
    # внутри _concat: first=part1 (с ad вставим конкатом), second=part2 — но нам нужен
    # concat из трёх. Обёрнём: part1+ad как единый, затем part2.
    return _concat_chain([part1, ad], part2)


def _concat_chain(parts: list[Path], rest: Path | None) -> tuple[Path, Path]:
    """Склеивает parts+rest последовательно и возвращает (head, tail) для _concat.
    Упрощение: склеиваем всё сразу в один файл через concat demuxer и обёртка
    _concat вызывается как first=whole, second=rest(если rest есть)."""
    # Для простоты: сразу склеиваем все в workdir/_chain и возвращаем (whole, rest)
    # — но это ломает сигнатуру. Поэтому делаем так: вызываем concat всех в один файл
    # и храним в module-scope не можем — вместо этого сразу перекодируем.
    # Проще: склеиваем parts в один файл, добавляем rest в конец через _concat.
    joined = _concat_all(parts, parts[0].parent)
    return joined, rest  # type: ignore[return-value]


def _concat(first: Path, second: Path, out: Path, workdir: Path) -> Path:
    """Конкат с приведением к единым параметрам (кодеки могут не совпасть)."""
    import json

    def meta(p: Path) -> tuple[int, int, str]:
        raw = _run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
             "-select_streams", "v:0", str(p)],
            timeout=60,
        )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"streams": []}
        s = (data.get("streams") or [{}])[0]
        return int(s.get("width") or 0), int(s.get("height") or 0), str(s.get("codec_name") or "")

    w1, h1, c1 = meta(first)
    w2, h2, c2 = meta(second)

    concat_list = workdir / "concat.txt"

    def norm(p: Path, tag: str) -> Path:
        target = workdir / f"{tag}.mp4"
        _run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(p),
             "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
             str(target)],
            timeout=3600,
        )
        return target

    # Всегда перекодируем оба ролика в идентичные параметры — надёжнее, чем stream-copy.
    n1 = norm(first, "norm1")
    n2 = norm(second, "norm2")
    concat_list.write_text(
        f"file '{n1.as_posix()}'\nfile '{n2.as_posix()}'\n", encoding="utf-8"
    )
    _run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
         "-i", str(concat_list), "-c", "copy", str(out)],
        timeout=3600,
    )
    return out


def _concat_all(parts: list[Path], workdir: Path) -> Path:
    out = workdir / "_joined.mp4"
    current = parts[0]
    for part in parts[1:]:
        tmp = workdir / "_tmp_join.mp4"
        _concat(current, part, tmp, workdir)
        current = tmp
    if out.exists():
        out.unlink()
    import shutil

    shutil.move(str(current), str(out))
    return out
