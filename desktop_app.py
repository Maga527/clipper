import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox
import customtkinter as ctk

if getattr(sys, "frozen", False):
    exe_dir = Path(sys.executable).parent
    os.chdir(exe_dir)
    os.environ["PATH"] = str(exe_dir) + os.pathsep + os.environ.get("PATH", "")
else:
    os.chdir(Path(__file__).resolve().parent)

from app import config
from app.clips import clip_paths
from app.db import Database
from app.jobs import JobManager
from app.media import ensure_media_tools

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class ClipperDesktopApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Clipper — Нарезка вертикальных клипов")
        self.geometry("1180x780")
        self.minsize(980, 660)

        ensure_media_tools()
        config.ensure_dirs()
        self.db = Database(config.DB_PATH)
        self.jobs = JobManager(self.db)
        self.jobs.start()
        for vid in self.db.recover_incomplete():
            self.jobs.enqueue(vid)

        self.selected_video_id: str | None = None
        self.selected_clip_id: str | None = None
        self.ad_file_path: Path | None = None

        self._build_ui()
        self.refresh_videos()
        self.after(1200, self._poll_status)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        top = ctk.CTkFrame(self, height=58, corner_radius=0)
        top.pack(fill="x", side="top")

        ctk.CTkLabel(top, text="CLIPPER", font=("Segoe UI", 20, "bold")).pack(side="left", padx=18, pady=12)
        self.upload_btn = ctk.CTkButton(top, text="+ Загрузить видео", command=self.upload_video_dialog, height=34)
        self.upload_btn.pack(side="left", padx=8)

        self.status_label = ctk.CTkLabel(top, text="Готов к работе", text_color="#9ca3af", font=("Segoe UI", 13))
        self.status_label.pack(side="left", padx=14)

        self.progress_bar = ctk.CTkProgressBar(top, width=220)
        self.progress_bar.set(0)
        self.progress_bar.pack(side="right", padx=18)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=12)

        left = ctk.CTkFrame(body, width=280)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.pack_propagate(False)

        ctk.CTkLabel(left, text="Загруженные видео", font=("Segoe UI", 15, "bold")).pack(pady=(12, 8), padx=12,
                                                                                         anchor="w")
        self.videos_scroll = ctk.CTkScrollableFrame(left)
        self.videos_scroll.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        self.tabs = ctk.CTkTabview(body)
        self.tabs.pack(side="right", fill="both", expand=True)
        self.tab_clips = self.tabs.add("Клипы и оценки")
        self.tab_subs = self.tabs.add("Субтитры")
        self.tab_ads = self.tabs.add("Реклама")

        self._build_clips_tab()
        self._build_subs_tab()
        self._build_ads_tab()

    def _build_clips_tab(self) -> None:
        bar = ctk.CTkFrame(self.tab_clips, fg_color="transparent")
        bar.pack(fill="x", padx=8, pady=(4, 8))
        self.clips_header = ctk.CTkLabel(bar, text="Выберите видео слева", font=("Segoe UI", 15, "bold"))
        self.clips_header.pack(side="left")
        ctk.CTkButton(bar, text="Скачать все клипы", command=self.download_all_clips, width=160).pack(side="right")

        self.clips_scroll = ctk.CTkScrollableFrame(self.tab_clips)
        self.clips_scroll.pack(fill="both", expand=True, padx=6, pady=4)

    def _build_subs_tab(self) -> None:
        bar = ctk.CTkFrame(self.tab_subs, fg_color="transparent")
        bar.pack(fill="x", padx=8, pady=6)
        self.subs_clip_label = ctk.CTkLabel(bar, text="Клип не выбран", font=("Segoe UI", 14, "bold"))
        self.subs_clip_label.pack(side="left")

        ctk.CTkButton(bar, text="Сохранить .SRT", command=self.export_srt, width=130).pack(side="right", padx=4)
        ctk.CTkButton(bar, text="Вжечь субтитры в видео", command=self.burn_subtitles, width=180).pack(side="right",
                                                                                                       padx=4)
        ctk.CTkButton(bar, text="Сохранить текст", command=self.save_srt_text, width=130).pack(side="right", padx=4)

        self.srt_textbox = ctk.CTkTextbox(self.tab_subs, font=("Consolas", 13))
        self.srt_textbox.pack(fill="both", expand=True, padx=8, pady=8)

    def _build_ads_tab(self) -> None:
        box = ctk.CTkFrame(self.tab_ads)
        box.pack(fill="x", padx=12, pady=12)

        ctk.CTkButton(box, text="Выбрать рекламный ролик (MP4/MOV)", command=self.choose_ad_file).grid(row=0, column=0,
                                                                                                       padx=12, pady=12,
                                                                                                       sticky="w")
        self.ad_label = ctk.CTkLabel(box, text="Ролик не выбран", text_color="#9ca3af")
        self.ad_label.grid(row=0, column=1, padx=12, pady=12, sticky="w")

        ctk.CTkLabel(box, text="Позиция вставки:").grid(row=1, column=0, padx=12, pady=10, sticky="w")
        self.ad_pos_var = ctk.StringVar(value="В начало (Pre-roll)")
        ctk.CTkOptionMenu(
            box,
            variable=self.ad_pos_var,
            values=["В начало (Pre-roll)", "В середину (Mid-roll)", "В конец (Post-roll)"],
        ).grid(row=1, column=1, padx=12, pady=10, sticky="w")

        ctk.CTkLabel(box, text="Секунда для середины:").grid(row=2, column=0, padx=12, pady=10, sticky="w")
        self.mid_sec_entry = ctk.CTkEntry(box, width=100)
        self.mid_sec_entry.insert(0, "10")
        self.mid_sec_entry.grid(row=2, column=1, padx=12, pady=10, sticky="w")

        self.ad_clip_info = ctk.CTkLabel(box, text="Целевой клип: не выбран (нажмите «В рекламу» на карточке клипа)")
        self.ad_clip_info.grid(row=3, column=0, columnspan=2, padx=12, pady=10, sticky="w")

        ctk.CTkButton(box, text="Собрать клип с рекламой", command=self.merge_ad_into_clip, height=38).grid(row=4,
                                                                                                            column=0,
                                                                                                            columnspan=2,
                                                                                                            padx=12,
                                                                                                            pady=14,
                                                                                                            sticky="w")

    def upload_video_dialog(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Выберите видеофайл",
            filetypes=[("Видео", "*.mp4 *.mkv *.mov *.avi *.webm"), ("Все файлы", "*.*")],
        )
        if not file_path:
            return
        src = Path(file_path)
        self.upload_btn.configure(state="disabled", text="Копирование...")

        def copy_worker() -> None:
            video_id = uuid.uuid4().hex
            video_dir = config.UPLOADS_DIR / video_id
            video_dir.mkdir(parents=True, exist_ok=True)
            target = video_dir / f"source{src.suffix.lower()}"
            shutil.copy2(src, target)
            self.db.create_video(video_id, src.name, target, target.stat().st_size)
            self.jobs.enqueue(video_id)
            self.after(0, lambda: self._on_uploaded(video_id))

        threading.Thread(target=copy_worker, daemon=True).start()

    def _on_uploaded(self, video_id: str) -> None:
        self.upload_btn.configure(state="normal", text="+ Загрузить видео")
        self.selected_video_id = video_id
        self.refresh_videos()

    def refresh_videos(self) -> None:
        for child in self.videos_scroll.winfo_children():
            child.destroy()
        videos = self.db.list_videos()
        if not videos:
            ctk.CTkLabel(self.videos_scroll, text="Пока нет видео", text_color="#6b7280").pack(pady=20)
            return
        if self.selected_video_id is None:
            self.selected_video_id = videos[0]["id"]

        for v in videos:
            is_sel = v["id"] == self.selected_video_id
            card = ctk.CTkFrame(self.videos_scroll, fg_color="#1f2937" if is_sel else "#111827")
            card.pack(fill="x", pady=4)
            btn = ctk.CTkButton(
                card,
                text=f"{v['original_name'][:26]}\n[{v['status']}] {v['progress']}% — {v['step'][:28]}",
                anchor="w",
                fg_color="transparent",
                hover_color="#374151",
                command=lambda vid=v["id"]: self.select_video(vid),
            )
            btn.pack(fill="x", padx=4, pady=4)

        self.render_clips()

    def select_video(self, video_id: str) -> None:
        self.selected_video_id = video_id
        self.refresh_videos()

    def _poll_status(self) -> None:
        if self.selected_video_id:
            v = self.db.get_video(self.selected_video_id)
            if v:
                self.progress_bar.set((v["progress"] or 0) / 100.0)
                if v["status"] == "error":
                    self.status_label.configure(text=f"Ошибка: {v['error']}", text_color="#ef4444")
                else:
                    self.status_label.configure(text=f"{v['step']} ({v['progress']}%)", text_color="#e5e7eb")
                if v["status"] in ("queued", "probing", "transcribing", "analyzing", "cutting"):
                    self.refresh_videos()
                elif v["status"] == "ready" and not self.clips_scroll.winfo_children():
                    self.refresh_videos()
        self.after(1500, self._poll_status)

    def render_clips(self) -> None:
        for child in self.clips_scroll.winfo_children():
            child.destroy()
        if not self.selected_video_id:
            return
        video = self.db.get_video(self.selected_video_id)
        clips = self.db.list_clips(self.selected_video_id)
        if not video:
            return
        self.clips_header.configure(text=f"{video['original_name']} — найдено клипов: {len(clips)}")

        if not clips:
            msg = video["error"] if video["status"] == "error" else f"Статус: {video['step']}..."
            ctk.CTkLabel(self.clips_scroll, text=msg, text_color="#9ca3af").pack(pady=30)
            return

        clips.sort(key=lambda c: c["score"] or 0, reverse=True)
        for idx, clip in enumerate(clips, 1):
            card = ctk.CTkFrame(self.clips_scroll)
            card.pack(fill="x", pady=6, padx=4)

            score = int(round(clip["score"] or 0))
