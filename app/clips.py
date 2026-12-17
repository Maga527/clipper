"""Аудио, границы клипов и нарезка через ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from . import config
from .media import MediaError, _CREATE_NO_WINDOW, _run


def extract_audio(source: Path, target: Path) -> Path:
    """16 кГц mono wav — формат, который ждёт whisper."""
    target.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(target),
        ],
        timeout=3600,
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise MediaError("Не удалось извлечь аудиодорожку из видео.")
    return target


def build_candidates(
    segments: list[dict[str, Any]],
    target_seconds: float = config.TARGET_CLIP_SECONDS,
    min_seconds: float = config.MIN_CLIP_SECONDS,
    max_seconds: float = config.MAX_CLIP_SECONDS,
) -> list[dict[str, Any]]:
    """Нарезает транскрипт на самодостаточные окна без перекрытий.

    Границы всегда привязаны к границам сегментов, поэтому клип не начинается
    и не заканчивается посреди слова. Каждому кандидату прилепливается список
    timestamp-слов внутри окна — он нужен и для оценки плотности, и ритма.
    """
    candidates: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        if not current:
            return
        start = current[0]["start"]
        end = current[-1]["end"]
        text = " ".join(segment["text"].strip() for segment in current).strip()
        words: list[dict[str, Any]] = []
        for segment in current:
            for word in segment.get("words") or []:
                if start <= word.get("start", -1) <= end:
                    words.append(word)
        if end - start >= min_seconds * 0.6 and text:
            candidates.append(
                {
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "text": text,
                    "words": words,
                }
            )
        current.clear()

    for segment in segments:
        if current:
            span = segment["end"] - current[0]["start"]
            gap = segment["start"] - current[-1]["end"]
            if span > max_seconds or (span >= target_seconds and gap >= 0.5):
                flush()
        current.append(segment)
        span = current[-1]["end"] - current[0]["start"]
        if span >= target_seconds and len(current) > 1:
            flush()
    flush()
    return candidates


def _crop_filter(width: int, height: int) -> str:
    """Статичный 9:16 без искажений — fallback, когда трекинг отключён/не сработал."""
    aspect = width / height if height else 16 / 9
    if aspect > 9 / 16:
        return "crop=ih*9/16:ih,scale=1080:1920,setsar=1"
    return "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1"


class FaceTracker:
    """Смещение окна 9:16 за лицом по кадрам.

    Кадры с шагом ~120 мс считываются ffmpeg-пайпом (BGR, маленький размер),
    лицо ищется Haar-каскадом из opencv (файл bundled, сеть не нужна).
    Центр окна сглаживается EMA-фильтром; если лицо пропало — окно плавно
    возвращается к центру. Если за весь клип лиц не было — клип режется
    статично по центру (fallback).
    """

    SAMPLE_MS = 120
    FRAME_SIDE = 360  # высота образцов трекинга

    def __init__(self) -> None:
        self._cascade = None
        self._tried = False
        self._saw_face = False
        self._smooth_x: float | None = None

    def sample(self, frame) -> float | None:
        """frame — BGR-массив; возвращает desired-x центра окна в долях ширины."""
        if not self._tried:
            self._tried = True
            try:
                import cv2

                try:
                    cascade_dir = cv2.data.haarcascades
                except AttributeError:
                    # Замороженный exe без cv2.data: каскады лежат рядом с cv2.pyd.
                    cascade_dir = str(Path(cv2.__file__).parent / "data")
                cascade = cv2.CascadeClassifier(
                    cascade_dir + "haarcascade_frontalface_default.xml"
                )
                self._cascade = None if cascade.empty() else cascade
            except (ImportError, AttributeError, OSError):
                self._cascade = None
        if self._cascade is None:
            return None
        try:
            import cv2

            height, width = frame.shape[:2]
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            min_side = min(width, height)
            min_box = max(40, min_side // 12)
            faces = self._cascade.detectMultiScale(
                gray, 1.1, 5, minSize=(min_box, min_box), flags=cv2.CASCADE_SCALE_IMAGE
            )
        except Exception:
            return None
        faces = tuple(faces)
        if faces:
            x, _y, w, _h = max(faces, key=lambda face: face[2] * face[3])
            target = (x + w / 2) / max(1, width)
            self._saw_face = True
        else:
            target = 0.5  # нет лица — к центру
        if self._smooth_x is None:
            self._smooth_x = target
        else:
            self._smooth_x = 0.65 * self._smooth_x + 0.35 * target
        return self._smooth_x

    def saw_face(self) -> bool:
        return self._saw_face


def _track_face_offsets(source: Path, start: float, duration: float) -> list[dict[str, float]]:
    """Сэмплирует кадры и возвращает [(t, x)] — время внутри клипа и желаемое
    положение центра окна в долях ширины кадра."""
    tracker = FaceTracker()
    offsets: list[dict[str, float]] = []
    frame_side = FaceTracker.FRAME_SIDE
    try:
        process = subprocess.Popen(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(source),
                "-vf",
                f"fps={1000 / FaceTracker.SAMPLE_MS},scale=-2:{frame_side}",
                "-pix_fmt",
                "bgr24",
                "-an",
                "-f",
                "rawvideo",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return offsets
    assert process.stdout is not None
    # scale=-2 даёт чётную ширину, заранее неизвестную; берём её из ffprobe
    # исходника: размер кадра = ширина*высота*3.
    import json as _json

    try:
        raw = _run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
             "-select_streams", "v:0", str(source)],
            timeout=60,
        )
        probe_data = _json.loads(raw)
    except Exception:
        probe_data = {"streams": []}
    streams = probe_data.get("streams") or []
    if not streams:
        process.kill()
        return offsets
    try:
        sw = int(streams[0]["width"])
        sh = int(streams[0]["height"])
    except (KeyError, ValueError, TypeError):
        sw, sh = 0, 0
    frame_w = round((frame_side * sw / max(1, sh)) // 2 * 2)
    frame_size = frame_w * frame_side * 3
    clock = 0.0
    try:
        while True:
            chunk = process.stdout.read(frame_size)
            if len(chunk) < frame_size:
                break
            import numpy as np

            frame = np.frombuffer(chunk, dtype=np.uint8).reshape(frame_side, frame_w, 3)
            x = tracker.sample(frame)
            if x is None:
                break
            offsets.append({"t": clock, "x": x})
            clock += FaceTracker.SAMPLE_MS / 1000.0
    except (ImportError, ValueError):
        pass
    finally:
        process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.SubprocessError:
            pass
    return offsets


def cut_clip(
    source: Path,
    start: float,
    end: float,
    out_path: Path,
    width: int,
    height: int,
    tracking: bool = True,
) -> Path:
    """Нарезка 1080x1920 (9:16). При tracking=True окно едет за лицом."""
    duration = max(0.5, end - start)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    offsets: list[dict[str, float]] = []
    if tracking and width >= height and 9 / 16 < max(1, width / max(1, height)):
        offsets = _track_face_offsets(source, start, duration)
    # Упрощённый и надёжный подход: фильтр crop вычисляется через t.
    return _run_cut(source, start, duration, out_path, width, height, offsets)


def _run_cut(
    source: Path,
    start: float,
    duration: float,
    out_path: Path,
    width: int,
    height: int,
    offsets: list[dict[str, float]] | None = None,
) -> Path:
    static_vf = _crop_filter(width, height)
    vf = static_vf + ",scale=1080:1920,setsar=1"
    if static_vf.startswith("crop="):
        vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1"
    # Если есть трекинг и окно шире 9:16 — динамический crop по t.
    if offsets and 9 / 16 < max(1, width / max(1, height)):
        vf = (
            "crop=ih*9/16:ih:x='"
            + _x_expression(offsets, width, height)
            + "',scale=1080:1920,setsar=1"
        )
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            str(source),
            "-t",
            f"{duration:.3f}",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(out_path),
        ],
        timeout=3600,
    )
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise MediaError(f"ffmpeg не создал клип {out_path.name}.")
    return out_path


def _x_expression(offsets: list[dict[str, float]], width: int, height: int) -> str:
    """x-выражение ffmpeg для crop: плоская сумма okон по t.

    Точек может быть тысячи (сэмплинг 120 мс), а у av_expr предел длины
    выражения (~4 кБ) — поэтому контрольные точки урезаются до MAX_POINTS,
    а термы складываются плоской суммой ``gte*lt*(..)`` без вложенных if()
    (вложенная цепочка на сотни термов не парсится ffmpeg-ом)."""
    if not offsets:
        return "(iw-ih*9/16)/2"
    max_points = 72
    if len(offsets) > max_points:
        last = len(offsets) - 1
        idxs = [round(j * last / (max_points - 1)) for j in range(max_points)]
        offsets = [offsets[i] for i in idxs]
    terms: list[str] = []
    for i, point in enumerate(offsets):
        t0 = max(0.0, float(point["t"]))
        t1 = float(offsets[i + 1]["t"]) if i + 1 < len(offsets) else t0 + 1.0
        desired = max(0.0, min(1.0, float(point["x"])))
        terms.append(f"gte(t,{t0:.3f})*lt(t,{t1:.3f})*(iw*{desired:.6f}-ih*9/16/2)")
    terms.append(f"gte(t,{float(offsets[-1]['t']):.3f})*(iw-ih*9/16)/2")
    # Округлим до чётного: crop требует чётных x.
    return f"trunc(({'+'.join(terms)})/2)*2"


def make_thumb(source: Path, at: float, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, at):.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(out_path),
        ],
        timeout=120,
    )
    return out_path


def clip_paths(clip_id: str) -> tuple[Path, Path]:
    return config.CLIPS_DIR / f"{clip_id}.mp4", config.THUMBS_DIR / f"{clip_id}.jpg"


def new_clip_id() -> str:
    return uuid.uuid4().hex


def cleanup_workdir(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)
