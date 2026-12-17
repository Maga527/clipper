# Clipper

Локальное веб-приложение: длинное видео → короткие вертикальные клипы для Shorts / Reels / TikTok.
Без облака, без Node.js и без сборки фронтенда.

**Текущий статус: этап 1.** Работает потоковая загрузка, проверка файла через `ffprobe`,
очередь в фоновом потоке, прогресс в браузере и библиотека видео. Транскрипция, нарезка,
оценка, субтитры и реклама подключаются на следующих этапах.

## Требования

- Python **3.11+** (проверено на 3.12).
- FFmpeg и ffprobe в `PATH` (проверено на FFmpeg 9.0.2, подойдёт 6.0+).
- Windows 10/11, macOS или Linux. Основная целевая ОС — Windows.

## Установка FFmpeg на Windows

Вариант 1, winget:

```powershell
winget install --id Gyan.FFmpeg -e
```

Вариант 2, вручную: скачайте сборку с [gyan.dev](https://www.gyan.dev/ffmpeg/builds/),
распакуйте, например, в `C:\ffmpeg` и добавьте `C:\ffmpeg\bin` в `PATH`
(«Параметры системы» → «Переменные среды» → `Path` → «Изменить» → «Создать»).

**Закройте и снова откройте терминал**, затем проверьте:

```powershell
ffmpeg -version
ffprobe -version
where.exe ffmpeg
where.exe ffprobe
```

Если обе команды выводят версию — всё готово. Если приложение пишет
`Не найдены ffmpeg и ffprobe в PATH` — PATH не подхватился: перезапустите терминал,
проверьте `where.exe ffmpeg` и при необходимости укажите полный путь к `bin` в PATH.

## Запуск

```powershell
cd clipper
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Откройте <http://127.0.0.1:8000>.

Если PowerShell запрещает активацию venv:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## Проверка этапа 1

Сгенерируйте 60-секундное тестовое видео (в папке `clipper`):

```powershell
ffmpeg -y -f lavfi -i "testsrc2=size=1280x720:rate=30" -f lavfi -i "sine=frequency=440:sample_rate=48000" -t 60 -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac -b:a 128k -shortest test_60s.mp4
```

Загрузите его через браузер. Ожидаемый путь карточки:

`В очереди → Проверка 10% → Готово 100%`

После проверки карточка показывает `1:00`, `1280×720`, `30 fps`, «аудио есть».
Файл лежит в `data/uploads/<video_id>/source.mp4`, запись — в `data/clipper.db`.

Проверка через API (сервер должен быть запущен):

```powershell
curl.exe -X POST "http://127.0.0.1:8000/api/videos?filename=test_60s.mp4" -H "Content-Type: video/mp4" --data-binary "@test_60s.mp4"
curl.exe http://127.0.0.1:8000/api/videos
```

## API этапа 1

| Метод | Путь | Что делает |
|---|---|---|
| `POST` | `/api/videos?filename=...` | Потоковая загрузка тела запроса; ответ `201` и `video_id` |
| `GET` | `/api/videos` | Список видео, новые сверху |
| `GET` | `/api/videos/{id}` | Статус: `queued`, `probing`, `transcribing`, `analyzing`, `cutting`, `ready`, `error`; прогресс, шаг, ошибка, метаданные |

Загрузка идёт без `multipart/form-data`: браузер отправляет файл телом запроса,
сервер пишет его на диск чанками через `Request.stream()`. Файл не читается в память целиком.
Лимит — 20 ГиБ, меняется переменной `CLIPPER_MAX_UPLOAD_BYTES`.

## Где лежат файлы

```
clipper/
  app/                  код приложения
  data/
    uploads/<uuid>/source.<ext>   исходники
    clips/                        клипы (этап 2)
    thumbs/                       превью (этап 2)
    clipper.db                    SQLite-метаданные
```

Каталог данных можно перенести переменной `CLIPPER_DATA_DIR`.

## Устройство этапа 1

- `app/main.py` — роуты, streaming-загрузка, отдача UI.
- `app/jobs.py` — один фоновый worker; очередь не блокирует event loop.
- `app/media.py` — `ffprobe`/`ffmpeg` через `subprocess.run` со списком аргументов, без `shell=True`.
- `app/db.py` — SQLite из stdlib, WAL. После перезапуска незавершённые задачи возвращаются в очередь.
- `app/config.py` — пути и лимиты.
- `app/static/` — один HTML, один CSS, один JS. Без npm.

Ошибки ffmpeg/ffprobe сохраняются в БД и показываются в карточке текстом, а не как `500`.
Одновременно обрабатывается один файл — это предсказуемо по CPU/RAM для длинных видео.

## Дальше по этапам

2. faster-whisper, транскрипт, кандидаты по паузам, вертикальная нарезка 1080×1920, тумбнейлы.
3. `docs/criteria.md` с исследованием и 8–12 проверяемыми признаками, `scoring.py`, прозрачная разбивка балла.
4. Субтитры (.srt / hard-sub) и рекламные вставки pre/mid/post-roll.

## Частые проблемы

- **`ffmpeg` не найден** — см. раздел установки; приложение намеренно не стартует без него.
- **Порт 8000 занят** — запустите с `--port 8001` и откройте новый адрес.
- **Загрузка отклонена** — проверьте расширение и лимит; текст ошибки показывается под формой.
- **Долгая проверка** — `ffprobe` читает заголовки; для повреждённого файла дождитесь текста ошибки.
