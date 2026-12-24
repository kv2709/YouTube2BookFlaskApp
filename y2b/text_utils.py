"""Утилиты для работы с текстом: извлечение ID, построение абзацев, разбиение.

Порт src/lib/y2b/text-utils.ts (исходник — core/text_utils.py GUI-приложения).
"""
from __future__ import annotations

import re
from typing import Optional

_ID_PATTERNS = [
    r"(?:v=|\/)([0-9A-Za-z_-]{11}).*",
    r"(?:embed\/)([0-9A-Za-z_-]{11})",
    r"(?:youtu\.be\/)([0-9A-Za-z_-]{11})",
]


def extract_video_id(url: str) -> Optional[str]:
    for pattern in _ID_PATTERNS:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    if re.fullmatch(r"[0-9A-Za-z_-]{11}", url.strip()):
        return url.strip()
    return None


def build_paragraphs(transcript: list[dict]) -> list[str]:
    """Собирает абзацы из фрагментов субтитров ({text, start, duration})."""
    paragraphs: list[str] = []
    current: list[str] = []
    current_len = 0
    last_end = 0.0

    for fragment in transcript:
        text = fragment["text"].strip()
        if not text:
            continue
        start = fragment["start"]
        gap = start - last_end if last_end else 0
        first_char = text[0] if text else ""
        new_para = (
            gap > 1.5
            or current_len + len(text) > 280
            or (first_char == first_char.upper() and last_end != 0 and gap > 0.8)
        )
        if new_para and current:
            paragraphs.append(" ".join(current))
            current = []
            current_len = 0
        current.append(text)
        current_len += len(text) + 1
        last_end = start + (fragment.get("duration") or 0)

    if current:
        paragraphs.append(" ".join(current))

    cleaned: list[str] = []
    for raw in paragraphs:
        p = re.sub(r"\s+", " ", raw).strip()
        p = re.sub(r"\[.*?\]", "", p)
        if len(p) > 50:
            p = re.sub(r"\(.*?\)", "", p)
        if len(p) > 20:
            cleaned.append(p)
    return cleaned


def split_text_for_ai(text: str, max_chars: int = 80000) -> list[str]:
    parts: list[str] = []
    current = ""
    for para in text.split("\n"):
        if len(current) + len(para) + 2 > max_chars:
            if current:
                parts.append(current.strip())
            current = para
        else:
            current = f"{current}\n{para}" if current else para
    if current:
        parts.append(current.strip())
    return parts


def sanitize_filename(title: str, max_len: int = 100) -> str:
    s = re.sub(r'[\\/*?:"<>|]', "", title).strip()
    s = re.sub(r"^[.\s]+|[.\s]+$", "", s)
    return s[:max_len]
