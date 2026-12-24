"""Получение транскрипта с YouTube и перевод на русский.

Порт src/lib/y2b/transcript.ts (исходник — core/transcript.py):
русские субтитры → английские + перевод → любой язык.
Родной перевод YouTube заменён цепочкой бесплатных переводчиков.

Загрузка субтитров многоступенчатая:
1) библиотека youtube-transcript-api (внутренний API плеера → страница видео);
2) собственный запрос к внутреннему API плеера (ANDROID-клиент);
3) разбор страницы видео с cookie согласия (обход стенки согласия в ЕС).
Все сетевые вызовы идут через _robust_get: браузерный User-Agent,
таймаут и повторы для временных сбоев (429/5xx/сеть).
"""
from __future__ import annotations

import html as html_mod
import json
import re
import time
import urllib.parse
from typing import Callable, List, Optional

import requests

Logger = Callable[[str], None]
ProgressFn = Callable[[int, str], None]

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
INNERTUBE_URL = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"
INNERTUBE_VERSION = "20.10.38"
INNERTUBE_UA = f"com.google.android.youtube/{INNERTUBE_VERSION} (Linux; U; Android 14)"
REQUEST_TIMEOUT = 20


class _Retry(Exception):
    """Временный сбой: 429/5xx/сеть — стоит повторить запрос."""


def _robust_get(url: str, headers: Optional[dict] = None, data: Optional[dict] = None,
                tries: int = 3) -> requests.Response:
    base = {"User-Agent": BROWSER_UA,
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"}
    if headers:
        base.update(headers)
    last: Optional[Exception] = None
    for attempt in range(1, tries + 1):
        try:
            res = requests.get(url, headers=base, data=data, timeout=REQUEST_TIMEOUT)
            if res.status_code == 429 or res.status_code >= 500:
                raise _Retry(f"HTTP {res.status_code}")
            return res
        except (_Retry, requests.RequestException) as e:
            last = e
            if attempt < tries:
                time.sleep(attempt * 1.5)
    raise last if isinstance(last, Exception) else RuntimeError(last)


def _robust_post_json(url: str, payload: dict, headers: Optional[dict] = None,
                      tries: int = 3) -> requests.Response:
    base = {"Content-Type": "application/json"}
    if headers:
        base.update(headers)
    last: Optional[Exception] = None
    for attempt in range(1, tries + 1):
        try:
            res = requests.post(url, json=payload, headers=base, timeout=REQUEST_TIMEOUT)
            if res.status_code == 429 or res.status_code >= 500:
                raise _Retry(f"HTTP {res.status_code}")
            return res
        except (_Retry, requests.RequestException) as e:
            last = e
            if attempt < tries:
                time.sleep(attempt * 1.5)
    raise last if isinstance(last, Exception) else RuntimeError(last)


def _error_text(e: Exception) -> str:
    raw = str(e)
    return re.sub(r"^\[YoutubeTranscript\]\s*🚨\s*", "", raw)


def _humanize_error(text: str) -> str:
    m = re.search(r"No transcripts are available in (\S+)", text)
    if m:
        return f"На видео нет субтитров на языке «{m.group(1)}»"
    m = re.search(r"Available languages:\s*(.+)$", text)
    if m:
        return f"На видео есть субтитры на языках: {m.group(1).strip()}"
    if re.search(r"No transcripts are available", text, re.I):
        return "У этого видео нет субтитров."
    if re.search(r"Transcript is disabled", text, re.I):
        return "Субтитры для этого видео отключены."
    if re.search(r"captcha|too many requests", text, re.I):
        return "YouTube требует капчу: слишком много запросов с этого адреса. Попробуйте позже."
    if "429" in text:
        return "YouTube временно ограничил запросы с этого адреса (429). Попробуйте позже."
    if "LOGIN_REQUIRED" in text:
        return "YouTube требует подтверждение доступа: запросы с этого адреса ограничены."
    if re.search(r"unavailable|no longer available", text, re.I):
        return "Видео недоступно: удалено, приватное или ограничено по региону."
    if re.search(r"timeout|aborted", text, re.I):
        return "YouTube не ответил вовремя. Проверьте соединение и попробуйте снова."
    if re.search(r"fetch failed|network|ENOTFOUND|ECONNRESET|EAI_AGAIN", text, re.I):
        return "Не удалось соединиться с YouTube."
    return text


def _error_kind(text: str) -> str:
    if re.search(r"капчу|429|LOGIN_REQUIRED|подтверждение доступа|ограничил запросы", text, re.I):
        return "blocked"
    if re.search(r"Видео недоступно|не открылась", text, re.I):
        return "unavailable"
    if re.search(r"нет субтитров|нет на языке|отключены|список дорожек пуст", text, re.I):
        return "empty"
    return "other"


def _to_fragments(raw: List[dict]) -> List[dict]:
    if not raw:
        return []
    max_offset = max(r["offset"] for r in raw)
    is_ms = max_offset > 1_000_000
    return [
        {
            "text": r["text"],
            "start": r["offset"] / 1000 if is_ms else r["offset"],
            "duration": r["duration"] / 1000 if is_ms else r["duration"],
        }
        for r in raw
        if r["text"].strip()
    ]


# ------------------------------------------------------------
# Собственные источники списка дорожек субтитров
# ------------------------------------------------------------

def _extract_json_object(page_html: str, var_name: str) -> Optional[dict]:
    token = f"var {var_name} = "
    start = page_html.find(token)
    if start == -1:
        return None
    begin = start + len(token)
    depth = 0
    in_string = False
    escaped = False
    for i in range(begin, len(page_html)):
        ch = page_html[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(page_html[begin:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _tracks_via_innertube(video_id: str) -> List[dict]:
    res = _robust_post_json(
        INNERTUBE_URL,
        {
            "videoId": video_id,
            "context": {"client": {"clientName": "ANDROID", "clientVersion": INNERTUBE_VERSION}},
        },
        headers={"User-Agent": INNERTUBE_UA},
    )
    if not res.ok:
        raise RuntimeError(f"внутренний API ответил ошибкой HTTP {res.status_code}")
    data = res.json()
    tracks = (data.get("captions") or {}).get("playerCaptionsTracklistRenderer", {}).get(
        "captionTracks", [])
    if tracks:
        return tracks
    status = (data.get("playabilityStatus") or {}).get("status")
    if status and status != "OK":
        if status == "LOGIN_REQUIRED":
            raise RuntimeError("YouTube требует подтверждение доступа (LOGIN_REQUIRED)")
        raise RuntimeError(f"Видео недоступно ({status})")
    return []


def _tracks_via_page(video_id: str) -> List[dict]:
    # SOCS=CAI закрывает стенку согласия cookie в странах ЕС
    res = _robust_get(f"https://www.youtube.com/watch?v={video_id}",
                      headers={"Cookie": "SOCS=CAI"})
    if not res.ok:
        raise RuntimeError(f"страница видео ответила ошибкой HTTP {res.status_code}")
    page = res.text
    if "g-recaptcha" in page:
        raise RuntimeError("YouTube требует капчу: слишком много запросов с этого адреса")
    if '"playabilityStatus"' not in page:
        raise RuntimeError("Видео недоступно (страница не открылась)")
    player = _extract_json_object(page, "ytInitialPlayerResponse") or {}
    tracks = (player.get("captions") or {}).get("playerCaptionsTracklistRenderer", {}).get(
        "captionTracks", [])
    if tracks:
        return tracks
    status = (player.get("playabilityStatus") or {}).get("status")
    if status and status != "OK":
        raise RuntimeError(f"Видео недоступно ({status})")
    return []


def _list_tracks(video_id: str, on_log: Optional[Logger] = None) -> List[dict]:
    reasons: List[str] = []
    empty_evidence = False

    try:
        tracks = _tracks_via_innertube(video_id)
        if tracks:
            return tracks
        empty_evidence = True
    except Exception as e:
        reason = _humanize_error(_error_text(e))
        if on_log:
            on_log(f"ℹ️ Внутренний API YouTube: {reason} — пробую через страницу видео")
        reasons.append(reason)

    try:
        tracks = _tracks_via_page(video_id)
        if tracks:
            return tracks
        empty_evidence = True
    except Exception as e:
        reasons.append(_humanize_error(_error_text(e)))

    if empty_evidence:
        raise RuntimeError("NO_SUBTITLES_AT_ALL")
    raise RuntimeError("; ".join(reasons))


def _pick_track(tracks: List[dict], langs: List[str]) -> Optional[dict]:
    for want in langs:
        for t in tracks:
            if t.get("languageCode") == want:
                return t
    for want in langs:
        base = want.split("-")[0]
        for t in tracks:
            if t.get("languageCode", "").split("-")[0] == base:
                return t
    return None


def _prefer_manual(tracks: List[dict]) -> dict:
    for t in tracks:
        if t.get("kind") != "asr":
            return t
    return tracks[0]


def _decode_entities(text: str) -> str:
    text = html_mod.unescape(text)
    return re.sub(r"&#x([0-9a-fA-F]+);", lambda m: chr(int(m.group(1), 16)), text)


def _parse_transcript_xml(xml_text: str, lang: str) -> List[dict]:
    results: List[dict] = []
    # Современный формат srv3: <p t="мс" d="мс"><s>слово</s>...</p>
    for m in re.finditer(r'<p\s+t="(\d+)"\s+d="(\d+)"[^>]*>([\s\S]*?)</p>', xml_text):
        text = ""
        for s in re.finditer(r"<s[^>]*>([^<]*)</s>", m.group(3)):
            text += s.group(1)
        if not text:
            text = re.sub(r"<[^>]+>", "", m.group(3))
        text = _decode_entities(text).strip()
        if text:
            results.append({"text": text, "duration": int(m.group(2)),
                            "offset": int(m.group(1)), "lang": lang})
    if results:
        return results
    # Классический формат: <text start="с" dur="с">текст</text>
    classic: List[dict] = []
    for m in re.finditer(r'<text start="([^"]*)" dur="([^"]*)">([^<]*)</text>', xml_text):
        classic.append({"text": _decode_entities(m.group(3)), "duration": float(m.group(2)),
                        "offset": float(m.group(1)), "lang": lang})
    return classic


def _fragments_from_track(track: dict) -> List[dict]:
    url = track["baseUrl"]
    res = _robust_get(url)
    if not res.ok:
        raise RuntimeError(f"HTTP {res.status_code} при загрузке дорожки субтитров")
    raw = _parse_transcript_xml(res.text, track.get("languageCode", ""))
    if not raw:
        sep = "&" if "?" in url else "?"
        res = _robust_get(f"{url}{sep}fmt=srv3")
        if res.ok:
            raw = _parse_transcript_xml(res.text, track.get("languageCode", ""))
    if not raw:
        raise RuntimeError("Дорожка субтитров пуста.")
    return raw


# ------------------------------------------------------------
# Библиотечный источник (youtube-transcript-api)
# ------------------------------------------------------------

def _try_library(video_id: str, langs: List[str]) -> dict:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return {"ok": None, "reason": "Библиотека субтитров не установлена."}

    candidates = langs if langs else [None]
    last_reason: Optional[str] = None
    for lang in candidates:
        try:
            if lang is None:
                fetched = YouTubeTranscriptApi().fetch(video_id)
            else:
                fetched = YouTubeTranscriptApi().fetch(video_id, languages=[lang])
            if fetched and fetched.snippets:
                raw = [{"text": s.text, "offset": s.start, "duration": s.duration}
                       for s in fetched.snippets]
                return {
                    "ok": {
                        "transcript": _to_fragments(raw),
                        "lang": lang or fetched.language_code or "??",
                        "isGenerated": True,
                    },
                    "reason": None,
                }
            last_reason = "Список дорожек пуст."
        except Exception as e:
            last_reason = _humanize_error(_error_text(e))
    return {"ok": None, "reason": last_reason}


def _try_own(video_id: str, langs: List[str], on_log: Optional[Logger] = None) -> dict:
    try:
        tracks = _list_tracks(video_id, on_log)
        languages = list(dict.fromkeys(t.get("languageCode", "") for t in tracks))
        if on_log:
            on_log(f"ℹ️ Доступные языки субтитров: {', '.join(languages)}")
        track = _pick_track(tracks, langs) if langs else _prefer_manual(tracks)
        if not track:
            return {"ok": None,
                    "reason": f"На видео нет субтитров на нужном языке (доступны: {', '.join(languages)})"}
        raw = _fragments_from_track(track)
        return {
            "ok": {
                "transcript": _to_fragments(raw),
                "lang": track.get("languageCode", "??"),
                "isGenerated": track.get("kind") == "asr",
            },
            "reason": None,
        }
    except Exception as e:
        text = _error_text(e)
        reason = "У этого видео нет субтитров." if text == "NO_SUBTITLES_AT_ALL" else text
        return {"ok": None, "reason": reason}


def _is_fatal(reason: str) -> bool:
    kind = _error_kind(reason)
    return kind in ("blocked", "unavailable")


def _translate_or_keep(ok: dict, on_log: Optional[Logger],
                       on_progress: Optional[ProgressFn]) -> dict:
    if on_progress:
        on_progress(20, "Перевожу на русский...")
    if on_log:
        on_log("⏳ Перевожу субтитры на русский...")
    translated = _translate_with_alternatives(ok["transcript"], on_log, on_progress)
    if translated:
        if on_log:
            on_log("✅ Перевод завершён!")
        return {"transcript": translated, "lang": "ru", "isGenerated": False}
    if on_log:
        on_log("⚠️ Перевод не удался — текст будет сохранён в оригинале.")
    return {"transcript": ok["transcript"], "lang": ok["lang"], "isGenerated": ok["isGenerated"]}


def _unavailable(error: str) -> dict:
    return {"transcript": None, "lang": None, "isGenerated": None, "error": error}


def get_transcript(video_id: str, on_log: Optional[Logger] = None,
                   on_progress: Optional[ProgressFn] = None) -> dict:
    last_reason = "Субтитры не найдены."

    # 1. Русские субтитры
    if on_progress:
        on_progress(8, "Ищу русские субтитры...")
    if on_log:
        on_log("⏳ Ищу русские субтитры...")
    ru = _try_library(video_id, ["ru"])
    if ru["ok"]:
        if on_log:
            on_log("✅ Найдены русские субтитры")
        return dict(ru["ok"])
    if ru["reason"]:
        last_reason = ru["reason"]
        if on_log:
            on_log(f"ℹ️ Русские субтитры: {ru['reason']}")

    ru_own = _try_own(video_id, ["ru"], on_log)
    if ru_own["ok"]:
        if on_log:
            on_log("✅ Найдены русские субтитры")
        return dict(ru_own["ok"])
    if ru_own["reason"]:
        last_reason = ru_own["reason"]
        if on_log:
            on_log(f"ℹ️ Русские субтитры: {ru_own['reason']}")

    if _is_fatal(last_reason):
        if on_log:
            on_log(f"❌ {last_reason}")
        return _unavailable(last_reason)

    # 2. Английские субтитры (+ перевод)
    if on_progress:
        on_progress(15, "Ищу английские субтитры...")
    if on_log:
        on_log("ℹ️ Ищу английские субтитры...")
    en = _try_library(video_id, ["en", "en-US", "en-GB"])
    if en["ok"]:
        if on_log:
            on_log("ℹ️ Найдены английские субтитры")
        return _translate_or_keep(en["ok"], on_log, on_progress)
    if en["reason"]:
        last_reason = en["reason"]
        if on_log:
            on_log(f"ℹ️ Английские субтитры: {en['reason']}")

    en_own = _try_own(video_id, ["en", "en-US", "en-GB"], on_log)
    if en_own["ok"]:
        if on_log:
            on_log("ℹ️ Найдены английские субтитры")
        return _translate_or_keep(en_own["ok"], on_log, on_progress)
    if en_own["reason"]:
        last_reason = en_own["reason"]
        if on_log:
            on_log(f"ℹ️ Английские субтитры: {en_own['reason']}")

    if _is_fatal(last_reason):
        if on_log:
            on_log(f"❌ {last_reason}")
        return _unavailable(last_reason)

    # 3. Любой доступный язык, текст сохраняется в оригинале
    if on_progress:
        on_progress(15, "Ищу субтитры на языке оригинала...")
    if on_log:
        on_log("ℹ️ Ищу субтитры на языке оригинала...")
    any_lang = _try_library(video_id, [])
    if any_lang["ok"]:
        if on_log:
            on_log(f"⚠️ Найдены только субтитры на языке: {any_lang['ok']['lang']}")
            on_log("⚠️ Текст будет сохранён в оригинале!")
        return dict(any_lang["ok"])
    if any_lang["reason"]:
        last_reason = any_lang["reason"]
        if on_log:
            on_log(f"ℹ️ Субтитры оригинала: {any_lang['reason']}")

    any_own = _try_own(video_id, [], on_log)
    if any_own["ok"]:
        if on_log:
            on_log(f"⚠️ Найдены только субтитры на языке: {any_own['ok']['lang']}")
            on_log("⚠️ Текст будет сохранён в оригинале!")
        return dict(any_own["ok"])
    if any_own["reason"]:
        last_reason = any_own["reason"]

    if on_log:
        on_log(f"❌ {last_reason}")
    return _unavailable(last_reason)


# ------------------------------------------------------------
# Перевод через альтернативные бесплатные сервисы
# (чанкование по 900 симв., критерий успеха >50% частей, иначе следующий движок)
# ------------------------------------------------------------

def _chunk_text(full_text: str, chunk_size: int = 900) -> List[str]:
    chunks: List[str] = []
    i = 0
    while i < len(full_text):
        chunk = full_text[i:i + chunk_size]
        if i + chunk_size < len(full_text):
            last_space = chunk.rfind(" ")
            if last_space > chunk_size - 100:
                chunk = chunk[:last_space]
        chunks.append(chunk)
        i += chunk_size
    return chunks


def _translate_chunk_google(text: str) -> Optional[str]:
    try:
        url = ("https://translate.googleapis.com/translate_a/single"
               "?client=gtx&sl=en&tl=ru&dt=t&q=" + urllib.parse.quote(text))
        res = _robust_get(url, headers={"User-Agent": "Mozilla/5.0"}, tries=1)
        if not res.ok:
            return None
        data = res.json()
        if not isinstance(data, list) or not isinstance(data[0], list):
            return None
        return "".join(part[0] if isinstance(part, list) else "" for part in data[0])
    except Exception:
        return None


def _translate_chunk_mymemory(text: str) -> Optional[str]:
    try:
        # MyMemory принимает максимум ~500 байт на запрос
        sentences = re.split(r"(?<=[.!?])\s+", text)
        out: List[str] = []
        for s in sentences:
            url = ("https://api.mymemory.translated.net/get?q="
                   + urllib.parse.quote(s[:480]) + "&langpair=en|ru")
            res = _robust_get(url, tries=1)
            if not res.ok:
                return None
            data = res.json()
            out.append((data.get("responseData") or {}).get("translatedText") or s)
        return " ".join(out)
    except Exception:
        return None


_ENGINES = [
    {"name": "Google", "fn": _translate_chunk_google},
    {"name": "MyMemory", "fn": _translate_chunk_mymemory},
]


def _translate_with_alternatives(raw_transcript: List[dict], on_log: Optional[Logger] = None,
                                 on_progress: Optional[ProgressFn] = None) -> Optional[List[dict]]:
    if on_log:
        on_log("⏳ Подготовка текста к переводу...")
    if on_progress:
        on_progress(25, "Подготовка текста...")

    full_text = " ".join(f["text"].strip() for f in raw_transcript if f["text"].strip())
    chunks = _chunk_text(full_text)
    success_engine: Optional[str] = None
    translated_chunks: List[str] = []

    for engine_idx, engine in enumerate(_ENGINES):
        if on_log:
            on_log(f"🔄 Пробую движок: {engine['name']}...")
        if on_progress:
            on_progress(30 + engine_idx * 15, f"Пробую {engine['name']}...")

        results: List[str] = []
        success_count = 0
        for i, chunk in enumerate(chunks):
            if on_progress:
                progress = 30 + engine_idx * 15 + round((i / len(chunks)) * 15)
                on_progress(progress, f"Переводим часть {i + 1}/{len(chunks)} ({engine['name']})...")
            translated = engine["fn"](chunk)
            if translated:
                results.append(translated)
                success_count += 1
            else:
                if on_log:
                    on_log(f"⚠️ Ошибка при переводе части {i + 1} ({engine['name']})")
                results.append(chunk)
            time.sleep(0.5)

        if success_count > len(chunks) * 0.5:
            success_engine = engine["name"]
            if on_log:
                on_log(f"✅ Движок {engine['name']} успешно справился! "
                       f"({success_count}/{len(chunks)} частей)")
            translated_chunks = results
            break
        if on_log:
            on_log(f"⚠️ Движок {engine['name']} не справился, пробую следующий...")

    if not success_engine:
        if on_log:
            on_log("❌ Ни один движок не справился. Будет сохранён оригинальный текст.")
        return None

    translated_text = " ".join(translated_chunks)
    safe_text = (translated_text
                 .replace(". ", ".|")
                 .replace("? ", "?|")
                 .replace("! ", "!|"))
    result: List[dict] = []
    start_time = 0
    for sent in safe_text.split("|"):
        s = sent.strip()
        if s:
            result.append({"text": s, "start": start_time, "duration": 5})
            start_time += 5

    if on_progress:
        on_progress(60, f"✅ Перевод завершён ({success_engine})")
    if on_log:
        on_log(f"✅ Перевод завершён с помощью {success_engine}!")
    return result
