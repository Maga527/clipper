"""SQLite-хранилище метаданных. sqlite3 из stdlib, без ORM."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id            TEXT PRIMARY KEY,
    original_name TEXT NOT NULL,
    source_path   TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'queued',
    progress      INTEGER NOT NULL DEFAULT 0,
    step          TEXT NOT NULL DEFAULT 'В очереди',
    error         TEXT,
    duration      REAL,
    width         INTEGER,
    height        INTEGER,
    fps           REAL,
    has_audio     INTEGER,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_videos_created_at ON videos(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);

CREATE TABLE IF NOT EXISTS segments (
    video_id TEXT NOT NULL,
    idx      INTEGER NOT NULL,
    start    REAL NOT NULL,
    end      REAL NOT NULL,
    text     TEXT NOT NULL,
    PRIMARY KEY (video_id, idx)
);

CREATE TABLE IF NOT EXISTS clips (
    id         TEXT PRIMARY KEY,
    video_id   TEXT NOT NULL,
    start      REAL NOT NULL,
    end        REAL NOT NULL,
    duration   REAL NOT NULL,
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'ready',
    error      TEXT,
    score      REAL,
    breakdown  TEXT,
    srt_text   TEXT,
    srt_path   TEXT,
    final_path TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clips_video ON clips(video_id, start);
"""

EDITABLE_COLUMNS = {
    "status",
    "progress",
    "step",
    "error",
    "duration",
    "width",
    "height",
    "fps",
    "has_audio",
}

IN_PROGRESS_STATUSES = ("queued", "probing", "transcribing", "analyzing", "cutting")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        data["has_audio"] = None if data["has_audio"] is None else bool(data["has_audio"])
        return data

    def create_video(
        self,
        video_id: str,
        original_name: str,
        source_path: Path,
        size_bytes: int,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO videos
                    (id, original_name, source_path, size_bytes, status, progress, step,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', 0, 'В очереди', ?, ?)
                """,
                (video_id, original_name, str(source_path), size_bytes, now, now),
            )
        video = self.get_video(video_id)
        assert video is not None
        return video

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        return self._row_to_dict(row)

    def list_videos(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM videos ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_dict(row) for row in rows if row is not None]

    def update_video(self, video_id: str, **fields: Any) -> None:
        unknown = set(fields) - EDITABLE_COLUMNS
        if unknown:
            raise ValueError(f"Нельзя изменить поля: {', '.join(sorted(unknown))}")
        if not fields:
            return
        fields["updated_at"] = utc_now()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [video_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE videos SET {assignments} WHERE id = ?", values)

    def replace_segments(self, video_id: str, segments: list[dict[str, Any]]) -> None:
        """Транскрипт перезаписывается целиком: повторная обработка не плодит дубли."""
        with self._connect() as conn:
            conn.execute("DELETE FROM segments WHERE video_id = ?", (video_id,))
            conn.executemany(
                "INSERT INTO segments (video_id, idx, start, end, text) VALUES (?, ?, ?, ?, ?)",
                [
                    (video_id, index, segment["start"], segment["end"], segment["text"])
                    for index, segment in enumerate(segments)
                ],
            )

    def get_segments(self, video_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT start, end, text FROM segments WHERE video_id = ? ORDER BY idx", (video_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def replace_clips(self, video_id: str, clips: list[dict[str, Any]]) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM clips WHERE video_id = ?", (video_id,))
            conn.executemany(
                """
                INSERT INTO clips (id, video_id, start, end, duration, text, status, score,
                                   breakdown, srt_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?)
                """,
                [
                    (
                        clip["id"],
                        video_id,
                        clip["start"],
                        clip["end"],
                        round(clip["end"] - clip["start"], 3),
                        clip["text"],
                        clip.get("score"),
                        clip.get("breakdown"),
                        clip.get("srt_text"),
                        utc_now(),
                    )
                    for clip in clips
                ],
            )

    def list_clips(self, video_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM clips WHERE video_id = ? ORDER BY start", (video_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def get_clip(self, clip_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return dict(row) if row is not None else None

    CLIP_EDITABLE = {"score", "breakdown", "srt_text", "srt_path", "final_path", "status", "error"}

    def update_clip(self, clip_id: str, **fields: Any) -> None:
        unknown = set(fields) - self.CLIP_EDITABLE
        if unknown:
            raise ValueError(f"Нельзя изменить поля клипа: {', '.join(sorted(unknown))}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [clip_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE clips SET {assignments} WHERE id = ?", values)

    def recover_incomplete(self) -> list[str]:
        """После рестарта возвращает незавершённые задачи в очередь."""
        now = utc_now()
        placeholders = ", ".join("?" for _ in IN_PROGRESS_STATUSES)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id FROM videos WHERE status IN ({placeholders}) ORDER BY created_at",
                IN_PROGRESS_STATUSES,
            ).fetchall()
            ids = [row["id"] for row in rows]
            if ids:
                conn.execute(
                    f"UPDATE videos SET status = 'queued', progress = 0, step = 'В очереди', "
                    f"error = NULL, updated_at = ? WHERE status IN ({placeholders})",
                    [now, *IN_PROGRESS_STATUSES],
                )
        return ids
