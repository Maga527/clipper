"use strict";

const POLL_INTERVAL_MS = 1500;

const STATUS_LABELS = {
  queued: "В очереди",
  probing: "Проверка",
  transcribing: "Транскрипция",
  analyzing: "Оценка",
  cutting: "Нарезка",
  ready: "Готово",
  error: "Ошибка",
};

const els = {
  dropzone: document.getElementById("dropzone"),
  fileInput: document.getElementById("file-input"),
  chooseButton: document.getElementById("choose-button"),
  selectedCard: document.getElementById("selected-card"),
  selectedName: document.getElementById("selected-name"),
  selectedMeta: document.getElementById("selected-meta"),
  clearButton: document.getElementById("clear-button"),
  uploadActions: document.getElementById("upload-actions"),
  uploadButton: document.getElementById("upload-button"),
  uploadProgress: document.getElementById("upload-progress"),
  uploadStatus: document.getElementById("upload-status"),
  uploadPercent: document.getElementById("upload-percent"),
  uploadBar: document.getElementById("upload-bar"),
  uploadError: document.getElementById("upload-error"),
  refreshButton: document.getElementById("refresh-button"),
  videoGrid: document.getElementById("video-grid"),
  emptyState: document.getElementById("empty-state"),
  videoCount: document.getElementById("video-count"),
};

let selectedFile = null;
let uploading = false;
let polling = false;
let pollTimer = null;

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 Б";
  const units = ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** index;
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h} ч ${String(m).padStart(2, "0")} мин`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function formatDate(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function showUploadError(message) {
  els.uploadError.textContent = message;
  els.uploadError.hidden = !message;
}

function setFile(file) {
  if (uploading) return;
  if (!file) return;
  selectedFile = file;
  els.selectedName.textContent = file.name;
  els.selectedMeta.textContent = `${formatBytes(file.size)} · ${(file.type || "видео").replace("video/", "").toUpperCase()}`;
  els.selectedCard.hidden = false;
  els.uploadActions.hidden = false;
  els.uploadProgress.hidden = true;
  els.uploadError.hidden = true;
  els.uploadBar.style.width = "0%";
  els.uploadButton.disabled = false;
  els.uploadButton.textContent = "Загрузить и проверить";
}

function clearFile() {
  if (uploading) return;
  selectedFile = null;
  els.fileInput.value = "";
  els.selectedCard.hidden = true;
  els.uploadActions.hidden = true;
  els.uploadProgress.hidden = true;
  els.uploadError.hidden = true;
}

function chooseFile() {
  if (!uploading) els.fileInput.click();
}

async function uploadSelected() {
  if (!selectedFile || uploading) return;
  uploading = true;
  showUploadError("");
  els.uploadButton.disabled = true;
  els.uploadButton.textContent = "Загружаем…";
  els.uploadProgress.hidden = false;
  els.uploadStatus.textContent = "Передаём файл на сервер…";
  els.uploadPercent.textContent = "0%";
  els.uploadBar.style.width = "0%";

  const file = selectedFile;
  const xhr = new XMLHttpRequest();
  const url = `/api/videos?filename=${encodeURIComponent(file.name)}`;

  await new Promise((resolve) => {
    xhr.open("POST", url, true);
    xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");

    xhr.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
      els.uploadBar.style.width = `${percent}%`;
      els.uploadPercent.textContent = `${percent}%`;
      if (percent === 100) els.uploadStatus.textContent = "Файл получен, начинаем проверку…";
    });

    xhr.addEventListener("load", () => {
      if (xhr.status === 201) {
        els.uploadBar.style.width = "100%";
        els.uploadPercent.textContent = "100%";
        els.uploadStatus.textContent = "Готово. Следим за проверкой ниже.";
        selectedFile = null;
        els.selectedCard.hidden = true;
        els.uploadButton.textContent = "Загрузка завершена";
        pollVideos();
      } else {
        let detail = `Сервер ответил ${xhr.status}.`;
        try {
          const payload = JSON.parse(xhr.responseText);
          if (payload.detail) detail = typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail);
        } catch (_) { /* ответ не JSON */ }
        uploadFailed(detail);
      }
      resolve();
    });

    xhr.addEventListener("error", () => {
      uploadFailed("Не удалось связаться с сервером. Проверьте, что uvicorn запущен.");
      resolve();
    });

    xhr.addEventListener("abort", () => {
      uploadFailed("Загрузка отменена.");
      resolve();
    });

    xhr.send(file);
  });

  uploading = false;
  els.uploadButton.disabled = false;
}

function uploadFailed(message) {
  showUploadError(message);
  els.uploadStatus.textContent = "Загрузка не завершена";
  els.uploadButton.disabled = false;
  els.uploadButton.textContent = "Повторить загрузку";
}

function metaItem(text) {
  const span = document.createElement("span");
  span.textContent = text;
  return span;
}

function createVideoCard(video) {
  const card = document.createElement("article");
  card.className = "video-card";

  const top = document.createElement("div");
  top.className = "card-top";

  const kind = document.createElement("span");
  kind.className = "file-kind";
  const extension = (video.original_name.split(".").pop() || "video").toUpperCase();
  kind.textContent = extension.length <= 5 ? extension : "VIDEO";

  const badge = document.createElement("span");
  badge.className = "status-badge";
  badge.dataset.status = video.status;
  badge.textContent = STATUS_LABELS[video.status] || video.status;
  top.append(kind, badge);

  const body = document.createElement("div");
  body.className = "card-body";

  const name = document.createElement("h3");
  name.className = "video-name";
  name.textContent = video.original_name;
  name.title = video.original_name;

  const meta = document.createElement("div");
  meta.className = "video-meta";
  meta.append(metaItem(formatBytes(video.size_bytes)));
  const uploaded = formatDate(video.created_at);
  if (uploaded) meta.append(metaItem(uploaded));
  if (video.duration) meta.append(metaItem(formatDuration(video.duration)));
  if (video.width && video.height) meta.append(metaItem(`${video.width}×${video.height}`));

  body.append(name, meta);

  if (video.status !== "ready") {
    const processing = document.createElement("div");
    processing.className = "processing";
    const row = document.createElement("div");
    row.className = "processing-row";

    const step = document.createElement("strong");
    step.textContent = video.error ? "Не удалось проверить файл" : video.step;
    const percent = document.createElement("span");
    percent.textContent = `${video.progress || 0}%`;
    row.append(step, percent);

    const track = document.createElement("div");
    track.className = "card-track";
    const fill = document.createElement("div");
    fill.className = "card-fill" + (video.status !== "error" ? " is-working" : "");
    fill.style.width = `${Math.max(0, Math.min(100, video.progress || 0))}%`;
    if (video.status === "error") fill.style.background = "var(--danger)";
    track.append(fill);
    processing.append(row, track);
    body.append(processing);
  }

  if (video.error) {
    const error = document.createElement("p");
    error.className = "card-error";
    error.textContent = video.error;
    body.append(error);
  }

  if (video.status === "ready") {
    const ready = document.createElement("div");
    ready.className = "card-ready";
    const fpsChip = document.createElement("span");
    fpsChip.className = "chip";
    fpsChip.textContent = video.fps ? `${video.fps} fps` : "fps н/д";
    const audioChip = document.createElement("span");
    audioChip.className = "chip";
    audioChip.textContent = video.has_audio ? "аудио есть" : "без аудио";
    ready.append(fpsChip, audioChip);
    body.append(ready);
  }

  const next = document.createElement("p");
  next.className = "card-next";
  next.textContent = video.status === "ready"
    ? "Клипы готовы — смотрите ниже"
    : "Обработка идёт в фоне, страницу можно не закрывать";
  body.append(next);

  card.append(top, body);
  if (video.status === "ready") attachClips(card, video);
  return card;
}

function clipTime(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function createClipItem(clip) {
  const item = document.createElement("article");
  item.className = "clip";

  const link = document.createElement("a");
  link.className = "clip-thumb";
  link.href = `/api/clips/${clip.id}/download`;
  link.title = "Скачать клип";

  const thumb = document.createElement("img");
  thumb.src = `/api/clips/${clip.id}/thumb`;
  thumb.alt = `Клип ${clipTime(clip.start)}`;
  thumb.loading = "lazy";

  const duration = document.createElement("span");
  duration.className = "clip-duration";
  duration.textContent = `${Math.round(clip.duration)} с`;

  link.append(thumb, duration);

  const text = document.createElement("p");
  text.className = "clip-text";
  const clean = (clip.text || "").replace(/\s+/g, " ").trim();
  text.textContent = clean.length > 160 ? `${clean.slice(0, 160)}…` : clean;

  const meta = document.createElement("div");
  meta.className = "clip-meta";

  const range = document.createElement("span");
  range.textContent = `${clipTime(clip.start)}–${clipTime(clip.end)}`;

  const download = document.createElement("a");
  download.className = "clip-download";
  download.href = `/api/clips/${clip.id}/download`;
  download.textContent = "Скачать";

  meta.append(range, download);

  item.append(link, text, meta);
  return item;
}

async function attachClips(card, video) {
  let clips;
  try {
    const response = await fetch(`/api/videos/${video.id}/clips`, { cache: "no-store" });
    if (!response.ok) return;
    const payload = await response.json();
    clips = payload.clips || [];
  } catch (error) {
    console.error("Не удалось получить клипы:", error);
    return;
  }
  if (clips.length === 0) return;

  const section = document.createElement("section");
  section.className = "clips";

  const header = document.createElement("div");
  header.className = "clips-header";
  const title = document.createElement("strong");
  title.textContent = `Клипы · ${clips.length}`;
  const downloadAll = document.createElement("button");
  downloadAll.className = "clips-download-all";
  downloadAll.type = "button";
  downloadAll.textContent = "Скачать всё";
  downloadAll.addEventListener("click", () => {
    for (const clip of clips) {
      const a = document.createElement("a");
      a.href = `/api/clips/${clip.id}/download`;
      a.download = "";
      document.body.append(a);
      a.click();
      a.remove();
    }
  });
  header.append(title, downloadAll);

  const grid = document.createElement("div");
  grid.className = "clips-grid";
  for (const clip of clips) grid.append(createClipItem(clip));

  section.append(header, grid);
  card.querySelector(".card-body")?.append(section);
}

async function pollVideos() {
  if (polling) return;
  polling = true;
  els.refreshButton.classList.add("refresh-spinning");
  try {
    const response = await fetch("/api/videos", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    renderVideos(payload.videos || []);
  } catch (error) {
    console.error("Не удалось получить список видео:", error);
  } finally {
    polling = false;
    els.refreshButton.classList.remove("refresh-spinning");
  }
}

function renderVideos(videos) {
  els.videoCount.textContent = String(videos.length);
  els.emptyState.hidden = videos.length > 0;
  els.videoGrid.replaceChildren();

  const fragment = document.createDocumentFragment();
  for (const video of videos) fragment.append(createVideoCard(video));
  els.videoGrid.append(fragment);
}

els.chooseButton.addEventListener("click", (event) => {
  event.stopPropagation();
  chooseFile();
});
els.dropzone.addEventListener("click", chooseFile);
els.dropzone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    chooseFile();
  }
});
els.fileInput.addEventListener("change", () => setFile(els.fileInput.files?.[0]));
els.clearButton.addEventListener("click", clearFile);
els.uploadButton.addEventListener("click", uploadSelected);
els.refreshButton.addEventListener("click", pollVideos);

for (const eventName of ["dragenter", "dragover"]) {
  els.dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!uploading) els.dropzone.classList.add("is-dragging");
  });
}
for (const eventName of ["dragleave", "drop"]) {
  els.dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    els.dropzone.classList.remove("is-dragging");
  });
}
els.dropzone.addEventListener("drop", (event) => {
  const file = event.dataTransfer?.files?.[0];
  if (file) setFile(file);
});
window.addEventListener("dragover", (event) => event.preventDefault());
window.addEventListener("drop", (event) => event.preventDefault());

pollVideos();
pollTimer = window.setInterval(() => {
  if (!document.hidden) pollVideos();
}, POLL_INTERVAL_MS);

window.addEventListener("beforeunload", () => window.clearInterval(pollTimer));
