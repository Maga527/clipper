"""Транскрипция через faster-whisper: одна модель на процесс, ленивая загрузка."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

# Используем локальный кэш, чтобы избежать PermissionError в системных папках
os.environ["HF_HOME"] = str(Path(__file__).parent.parent / ".cache")
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

# Локальный путь к модели или стандартное имя с Hugging Face
DEFAULT_LOCAL_PATH = Path(os.path.expanduser("~")) / "Downloads" / "faster-whisper-small"
MODEL_SIZE = os.getenv("CLIPPER_WHISPER_MODEL", str(DEFAULT_LOCAL_PATH) if DEFAULT_LOCAL_PATH.exists() else "small")
DEVICE = os.getenv("CLIPPER_WHISPER_DEVICE", "auto")
COMPUTE_TYPE = os.getenv("CLIPPER_WHISPER_COMPUTE", "auto")

_model = None
_model_key: tuple[str, str, str] | None = None
_force_cpu = False  # ставится в True, если CUDA/cublas падает во время инференса


# ── Патч av.open: убираем несуществующий параметр metadata_errors ──
# В faster-whisper 1.2.x функция decode_audio вызывает
#   av.open(file, mode="r", metadata_errors="ignore")
# но не все сборки PyAV (19.x) имеют этот параметр в сигнатуре.
# Патч гарантированно срабатывает до первого вызова av.open,
# независимо от того, запущен ли код из .venv или из собранного .exe.
def _patch_av_open() -> None:
    try:
        import av
        import av.container
        import faster_whisper.audio as fw_audio

        _orig_open = av.open

        def _safe_open(*args, **kwargs):
            kwargs.pop("metadata_errors", None)
            return _orig_open(*args, **kwargs)

        av.open = _safe_open
        av.container.open = _safe_open
        fw_audio.av.open = _safe_open
        logger.info("av.open patched (metadata_errors stripped)")
    except Exception as exc:
        logger.warning("av.open patch skipped: %s", exc)


_patch_av_open()


class TranscribeError(RuntimeError):
    """Ошибка распознавания, пригодная для показа пользователю."""


def _is_cuda_error(exc: BaseException) -> bool:
    """Признаки ошибки CUDA/cublas в тексте исключения."""
    text = str(exc).lower()
    return "cublas" in text or "cudart" in text or "cuda" in text


def _load_model():
    """Модель грузится один раз и переиспользуется между задачами."""
    global _model, _model_key, _force_cpu
    device = "cpu" if _force_cpu else DEVICE
    compute = "int8" if _force_cpu else COMPUTE_TYPE
    key = (MODEL_SIZE, device, compute)
    if _model is not None and _model_key == key:
        return _model
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # Понятная ошибка вместо трейсбека в UI.
        raise TranscribeError(
            "Не установлен faster-whisper. Выполните: pip install -r requirements.txt"
        ) from exc

    try:
        _model = WhisperModel(MODEL_SIZE, device=device, compute_type=compute)
    except Exception as exc:
        # device="auto" может выбрать CUDA и упасть на отсутствующей cublas64_*.dll.
        # Тогда один раз пробуем гарантированный CPU-режим.
        if not _force_cpu and device != "cpu":
            logger.warning("Model load failed (%s), retrying on CPU", exc)
            _force_cpu = True
            return _load_model()
        raise TranscribeError(f"Не удалось загрузить модель whisper «{MODEL_SIZE}»: {exc}") from exc
    _model_key = key
    logger.info("whisper model loaded: %s (%s/%s)", MODEL_SIZE, device, compute)
    return _model


def _transcribe_with_model(
    model,
    audio_path: Path,
    duration: float | None,
    on_progress: Callable[[float], None] | None,
) -> list[dict[str, Any]]:
    """Одна попытка распознавания выбранной моделью."""
    segments, info = model.transcribe(
        str(audio_path),
        language=None,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        word_timestamps=True,
        beam_size=5,
    )

    total = duration or getattr(info, "duration", 0) or 0
    result: list[dict[str, Any]] = []
    for segment in segments:
        text = (segment.text or "").strip()
        words = [
            {"start": round(word.start, 3), "end": round(word.end, 3), "word": word.word}
            for word in (getattr(segment, "words", None) or [])
        ]
        if text:
            result.append(
                {"start": round(segment.start, 3), "end": round(segment.end, 3), "text": text, "words": words}
            )
        if on_progress and total > 0:
            on_progress(min(segment.end / total, 0.99))
    if on_progress:
        on_progress(1.0)
    if not result:
        raise TranscribeError(
            "Речь не распознана. Проверьте, что в видео есть звуковая дорожка с речью."
        )
    return result


def transcribe(
    audio_path: Path,
    duration: float | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> list[dict[str, Any]]:
    """Возвращает сегменты: [{start, end, text, words: [{start, end, word}]}]."""
    global _force_cpu, _model, _model_key
    model = _load_model()
    try:
        return _transcribe_with_model(model, audio_path, duration, on_progress)
    except TranscribeError:
        raise
    except Exception as exc:
        if _force_cpu or DEVICE == "cpu" or not _is_cuda_error(exc):
            raise TranscribeError(f"Распознавание не запустилось: {exc}") from exc
        # Модель выбрана device="auto" и выбрала CUDA, но cublas64_*.dll
        # отсутствует — повторяем одну попытку в гарантированном CPU-режиме.
        logger.warning("CUDA error during transcription (%s), retrying on CPU", exc)
        _force_cpu = True
        _model = None
        _model_key = None
        try:
            return _transcribe_with_model(_load_model(), audio_path, duration, on_progress)
        except Exception as exc2:
            raise TranscribeError(f"Распознавание не запустилось: {exc2}") from exc2