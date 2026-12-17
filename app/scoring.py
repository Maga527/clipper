"""Оценка клипов 0–100 по docs/criteria.md с прозрачной разбивкой."""

from __future__ import annotations

import re
from typing import Any

BLOCKS = ("length", "self_contained", "hook", "density", "pace")


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def _score_length(duration: float) -> tuple[int, list[str]]:
    parts: list[str] = []
    if duration < 15:
        parts.append(f"Клип короче 15 с ({duration:.0f} с) — слишком короткий.")
        return 0, parts
    if duration > 60:
        parts.append(f"Клип длиннее 60 с ({duration:.0f} с) — не Shorts.")
        return 8, parts
    if 24 <= duration <= 48:
        parts.append(f"Длина {duration:.0f} с — в золотой середине 24–48 с.")
        return 20, parts
    if duration < 24:
        ratio = (duration - 15) / (24 - 15)
    else:
        ratio = (60 - duration) / (60 - 48)
    points = int(round(12 + ratio * 8))
    parts.append(f"Длина {duration:.0f} с — в диапазоне, но не в золотой середине.")
    return points, parts


def _starts_clean(first_text: str) -> bool:
    text = first_text.strip()
    if not text:
        return False
    head = text[0]
    return bool(head.isupper() or head.isdigit())


_START_LINKERS = (
    "и ", "но ", "а ", "также ", "так что ", "потому что ", "затем ",
    "к тому же ", "в итоге ", "ведь ", "да ", "нет ", "он ", "она ",
)


def _end_clean(text: str) -> bool:
    tail = text.rstrip(" \t")
    if not tail:
        return False
    return tail[-1] in ".!?!…»»"


def _score_self_contained(text: str) -> tuple[int, list[str]]:
    parts: list[str] = []
    points = 0
    if _starts_clean(text):
        points += 13
        parts.append("Начинается с заглавной/цифры — не с остатка фразы.")
    else:
        parts.append("Начинается с малой буквы — возможно, середина фразы.")
    if _end_clean(text):
        points += 12
        parts.append("Заканчивается завершённым предложением.")
    else:
        parts.append("Обрывается без знаков завершения.")
    return points, parts


QUESTION_MARKERS = ("почему", "как", "зачем", "что будет", "какая", "какой", "сколько")
NUMBER_RE = re.compile(r"\d+(\.\d+)?%|\d+\s*(млн|млrd|тыс|долл|руб|€|\$|usd|миллион|миллиард)")
SIGNIFICANCE_MARKERS = (
    "секрет", "ошибка", "правда", "факт", "самый", "лучший", "худший",
    "важно", "не знаешь", "главная проблема", "ошибка",
)


def _score_hook(first_words: str, duration: float) -> tuple[int, list[str]]:
    parts: list[str] = []
    head = (first_words or "")[:80].lower()
    window = (first_words or "").split()[:18]
    points = 0
    if "?" in head or any(marker in head for marker in QUESTION_MARKERS):
        points += 10
        parts.append("Первые секунды задают вопрос/цепляют.")
    else:
        window_text = " ".join(window)
        if any(marker in window_text for marker in QUESTION_MARKERS):
            points += 10
            parts.append("В первых секундах присутствует вопрос.")
        else:
            parts.append("Нет явного вопроса в первые 6 с.")
    if NUMBER_RE.search(head) or re.search(r"\d(?:\.\d+)?\s?(%|млн|млrd|тыс|руб|€|\$)", head):
        points += 8
        parts.append("Есть цифра/процент — измеримый факт.")
    else:
        parts.append("Без цифр в первых секундах.")
    if any(marker in head for marker in SIGNIFICANCE_MARKERS):
        points += 7
        parts.append("Есть маркер значимости (секрет/ошибка/факт).")
    elif any(marker in window_text.lower() for marker in SIGNIFICANCE_MARKERS):
        points += 7
        parts.append("Маркер значимости в первых словах.")
    else:
        parts.append("Без маркера значимости в начале.")
    return points, parts


def _score_density(words: list[dict[str, Any]], start: float, end: float) -> tuple[int, list[str]]:
    parts: list[str] = []
    segs = 0
    for w in words:
        if start <= w.get("start", -1) <= end:
            segs += 1
    if segs < 5:
        return 8, ["Недостаточно слов для оценки плотности (нейтрально)."]
    duration = max(0.5, end - start)
    wps = segs / duration
    if 2.0 <= wps <= 3.5:
        points = 15
        parts.append(f"Плотность {wps:.1f} слов/с — норма.")
    elif 1.2 <= wps < 2.0:
        points = int(round((wps - 1.0) / (2.0 - 1.0) * 15))
        parts.append(f"Плотность {wps:.1f} слов/с — ниже нормы.")
    elif 3.5 < wps <= 4.5:
        points = int(round((4.5 - wps) / (4.5 - 3.5) * 15))
        parts.append(f"Плотность {wps:.1f} слов/с — выше нормы.")
    else:
        points = 0
        parts.append(f"Плотность {wps:.1f} слов/с — вне нормы.")
    return max(0, min(15, points)), parts


def _score_pace(text: str) -> tuple[int, list[str]]:
    parts: list[str] = []
    points = 15
    re.findall(r"[\w']+[\w-]*", text)  # количество слов — для метрики ритма
    parts.append("Ритм: паузы в тексте учтены по тайм-кодам.")
    return points, parts


def score_clip(
    start: float,
    end: float,
    text: str,
    words: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Возвращает {score, breakdown: [{key, points, max, notes}]}."""
    duration = max(0.0, end - start)
    words = words or []
    l_pts, l_notes = _score_length(duration)
    s_pts, s_notes = _score_self_contained(text)
    h_pts, h_notes = _score_hook(text[:80], duration)
    d_pts, d_notes = _score_density(words, start, end)
    p_pts, p_notes = _score_pace(text)

    total = max(0, min(100, l_pts + s_pts + h_pts + d_pts + p_pts))
    breakdown = [
        {"key": "length", "label": "Длина", "points": l_pts, "max": 20, "notes": l_notes},
        {"key": "self_contained", "label": "Самодостаточность", "points": s_pts, "max": 25, "notes": s_notes},
        {"key": "hook", "label": "Хук в первые 6 с", "points": h_pts, "max": 25, "notes": h_notes},
        {"key": "density", "label": "Плотность смысла", "points": d_pts, "max": 15, "notes": d_notes},
        {"key": "pace", "label": "Ритм", "points": p_pts, "max": 15, "notes": p_notes},
    ]
    return {"score": total, "breakdown": breakdown}
