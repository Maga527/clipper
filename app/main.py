"""FastAPI-приложение: только роуты и streaming-загрузка."""

from __future__ import annotations

import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .clips import clip_paths
from .db import Database
from .jobs import JobManager
from .media import ensure_media_tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def _public_video(video: dict[str, Any]) -> dict[str, Any]:
    """Не отдаём наружу абсолютный путь; id называем video_id, как в API-контракте."""
    public = {key: value for key, value in video.items() if key != "source_path"}
    public["video_id"] = public.pop("id")
    return public


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    ensure_media_tools()
    config.ensure_dirs()
    database = Database(config.DB_PATH)
    jobs = JobManager(database)
    jobs.start()
    app.state.database = database
    app.state.jobs = jobs
    interrupted = database.recover_incomplete()
    for video_id in interrupted:
        jobs.enqueue(video_id)
    logger.info("Clipper started. Data dir: %s", config.DATA_DIR)
    try:
        yield
    finally:
        jobs.stop()


app = FastAPI(title="Clipper", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(config.INDEX_FILE, media_type="text/html; charset=utf-8")


@app.get("/api/videos")
def list_videos(request: Request) -> dict[str, list[dict[str, Any]]]:
    database: Database = request.app.state.database
    return {"videos": [_public_video(video) for video in database.list_videos()]}


@app.get("/api/videos/{video_id}")
def get_video(video_id: str, request: Request) -> dict[str, Any]:
    database: Database = request.app.state.database
    video = database.get_video(video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Видео не найдено.")
    return _public_video(video)


def _safe_original_name(filename: str) -> str:
    # Отрезаем и POSIX-, и Windows-пути; заголовок не используется как путь на диске.
    name = Path(filename.replace("\\", "/")).name.strip()
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    return name[:255] or "video"


def _read_declared_size(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный заголовок Content-Length.") from exc


@app.post("/api/videos", status_code=201)
async def upload_video(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=500, description="Имя загружаемого файла"),
) -> dict[str, Any]:
    original_name = _safe_original_name(filename)
    extension = Path(original_name).suffix.lower()
    if extension not in config.ALLOWED_VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(config.ALLOWED_VIDEO_EXTENSIONS))
        raise HTTPException(
            status_code=400,
            detail=f"Неподдерживаемое расширение «{extension or 'без расширения'}». Разрешены: {allowed}.",
        )

    declared = _read_declared_size(request)
    if declared is not None and declared > config.MAX_UPLOAD_BYTES:
        limit_gib = config.MAX_UPLOAD_BYTES / 1024**3
        raise HTTPException(status_code=413, detail=f"Файл больше лимита {limit_gib:.1f} ГиБ.")

    database: Database = request.app.state.database
    jobs: JobManager = request.app.state.jobs
    video_id = uuid.uuid4().hex
    video_dir = config.UPLOADS_DIR / video_id
    video_dir.mkdir(parents=True, exist_ok=False)
    target = video_dir / f"source{extension}"

    received = 0
    try:
        with target.open("wb") as output:
            async for chunk in request.stream():
                if not chunk:
                    continue
                received += len(chunk)
                if received > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Файл превысил лимит {config.MAX_UPLOAD_BYTES / 1024**3:.1f} ГиБ.",
                    )
                output.write(chunk)

        if received == 0:
            raise HTTPException(status_code=400, detail="Получен пустой файл.")
        if declared is not None and received != declared:
            raise HTTPException(
                status_code=400,
                detail=f"Загрузка неполная: получено {received} из {declared} байт.",
            )

        video = database.create_video(video_id, original_name, target, received)
        jobs.enqueue(video_id)
        logger.info("Uploaded %s (%d bytes) as %s", original_name, received, video_id)
        return _public_video(video)

    except HTTPException:
        shutil.rmtree(video_dir, ignore_errors=True)
        raise
    except OSError as exc:
        shutil.rmtree(video_dir, ignore_errors=True)
        logger.exception("Cannot save upload")
        raise HTTPException(
            status_code=500,
            detail=f"Не удалось сохранить загруженный файл: {exc}",
        ) from exc
    except Exception:
        shutil.rmtree(video_dir, ignore_errors=True)
        raise


@app.get("/api/videos/{video_id}/clips")
def list_clips(video_id: str, request: Request) -> dict[str, list[dict[str, Any]]]:
    database: Database = request.app.state.database
    if database.get_video(video_id) is None:
        raise HTTPException(status_code=404, detail="Видео не найдено.")
    return {"clips": database.list_clips(video_id)}


@app.get("/api/videos/{video_id}/transcript")
def get_transcript(video_id: str, request: Request) -> dict[str, Any]:
    database: Database = request.app.state.database
    if database.get_video(video_id) is None:
        raise HTTPException(status_code=404, detail="Видео не найдено.")
    segments = database.get_segments(video_id)
    return {"segments": segments, "count": len(segments)}


def _clip_file(clip_id: str, request: Request, suffix: str) -> Path:
    database: Database = request.app.state.database
    clip = database.get_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail="Клип не найден.")
    video_path, thumb_path = clip_paths(clip_id)
    path = thumb_path if suffix == "thumb" else video_path
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Файл клипа отсутствует на диске. Перезапустите обработку.")
    return path


@app.get("/api/clips/{clip_id}/download")
def download_clip(clip_id: str, request: Request) -> FileResponse:
    database: Database = request.app.state.database
    clip = database.get_clip(clip_id)
    path = _clip_file(clip_id, request, "video")
    assert clip is not None
    name = f"clip_{int(clip['start']):05d}s_{clip_id[:8]}.mp4"
    return FileResponse(path, media_type="video/mp4", filename=name)


@app.get("/api/clips/{clip_id}/preview")
def preview_clip(clip_id: str, request: Request) -> FileResponse:
    path = _clip_file(clip_id, request, "video")
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/clips/{clip_id}/thumb")
def clip_thumb(clip_id: str, request: Request) -> FileResponse:
    path = _clip_file(clip_id, request, "thumb")
    return FileResponse(path, media_type="image/jpeg")

