"""Очередь фоновой обработки: один worker, статусы в SQLite."""

from __future__ import annotations

import logging
import queue
import shutil
import threading
from pathlib import Path
from typing import Any

from . import config
from .clips import (
    build_candidates,
    clip_paths,
    cut_clip,
    extract_audio,
    make_thumb,
    new_clip_id,
)
from .db import Database
from .media import MediaError, probe
from .transcribe import TranscribeError, transcribe

logger = logging.getLogger(__name__)


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, (MediaError, TranscribeError)):
        return str(exc)
    logger.exception("Unexpected processing error", exc_info=exc)
    return f"Не удалось обработать видео: {exc}"


class JobManager:
    """Фоновая очередь. FastAPI-процесс не блокируется обработкой."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._worker, name="clipper-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._thread:
            self._thread.join(timeout=10)

    def enqueue(self, video_id: str) -> None:
        with self._lock:
            if video_id in self._pending:
                return
            self._pending.add(video_id)
        self._queue.put(video_id)

    def _worker(self) -> None:
        while not self._stop.is_set():
            video_id = self._queue.get()
            try:
                if video_id is None:
                    return
                self._process(video_id)
            finally:
                if video_id is not None:
                    with self._lock:
                        self._pending.discard(video_id)
                    self._queue.task_done()

    def _set(self, video_id: str, **fields: Any) -> None:
        self.database.update_video(video_id, **fields)

    def _remove_previous_clips(self, video_id: str) -> None:
        """Повторная обработка не должна оставлять мусор от прошлого прогона."""
        for clip in self.database.list_clips(video_id):
            for path in clip_paths(clip["id"]):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Cannot remove old clip file %s", path)

    def _process(self, video_id: str) -> None:
        video = self.database.get_video(video_id)
        if video is None:
            logger.warning("Video %s disappeared before processing", video_id)
            return

        workdir = config.DATA_DIR / "work" / video_id
        try:
            source = Path(video["source_path"])
            if not source.is_file():
                # Путь мог сохраниться при переезде проекта — ищем файл по id.
                fallback = config.DATA_DIR / "uploads" / video_id / "source.mp4"
                if fallback.is_file():
                    logger.info("Source %s missing, using fallback %s", source, fallback)
                    source = fallback
                    self.database.update_video(video_id, source_path=str(fallback))
            self._set(video_id, status="probing", progress=5, step="Проверяем параметры видео", error=None)
            info = probe(source)
            self._set(
                video_id,
                duration=info["duration"],
                width=info["width"],
                height=info["height"],
                fps=info["fps"],
                has_audio=1 if info["has_audio"] else 0,
            )

            if not info["has_audio"]:
                raise MediaError("В видео нет звуковой дорожки — распознавать нечего.")

            self._set(video_id, status="transcribing", progress=10, step="Извлекаем аудиодорожку")
            audio = extract_audio(source, workdir / "audio.wav")

            self._set(video_id, progress=15, step="Распознаём речь")
            last_reported = {"value": -1}

            def on_progress(ratio: float) -> None:
                percent = int(15 + ratio * 40)
                if percent != last_reported["value"]:
                    last_reported["value"] = percent
                    self._set(
                        video_id,
                        progress=percent,
                        step=f"Распознаём речь — {int(ratio * 100)}%",
                    )

            segments = transcribe(audio, info["duration"], on_progress)
            self.database.replace_segments(video_id, segments)
            logger.info("Transcribed %s: %d segments", video_id, len(segments))

            self._set(video_id, status="analyzing", progress=57, step="Ищем подходящие моменты")
            pages = build_candidates(segments)
            if not pages:
                raise MediaError(
                    "Не нашлось связного фрагмента нужной длины. Попробуйте видео с более плотной речью."
                )

            self._remove_previous_clips(video_id)
            self._set(video_id, status="cutting", progress=60, step=f"Нарезаем клипы: 0 из {len(pages)}")

            made: list[dict[str, Any]] = []
            for index, page in enumerate(pages, start=1):
                clip_id = new_clip_id()
                video_path, thumb_path = clip_paths(clip_id)
                cut_clip(
                    source,
                    page["start"],
                    page["end"],
                    video_path,
                    info["width"],
                    info["height"],
                )
                make_thumb(video_path, 1.0, thumb_path)
                made.append(
                    {
                        "id": clip_id,
                        "start": page["start"],
                        "end": page["end"],
                        "text": page["text"],
                    }
                )
                self._set(
                    video_id,
                    progress=int(60 + index / len(pages) * 38),
                    step=f"Нарезаем клипы: {index} из {len(pages)}",
                )

            self.database.replace_clips(video_id, made)
            self._set(
                video_id,
                status="ready",
                progress=100,
                step=f"Готово: {len(made)} клипов",
                error=None,
            )

        except Exception as exc:  # Любая ошибка должна попасть в UI текстом, а не в 500.
            self._set(
                video_id,
                status="error",
                progress=100,
                step="Обработка остановлена",
                error=_error_text(exc),
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
