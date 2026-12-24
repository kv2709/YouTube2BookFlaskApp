"""Flask-сервер YouTube → Книга.
Порт API-маршрутов веб-версии (src/app/api/convert-stream/route.ts и
src/app/api/ai-stream/route.ts) и утилиты src/lib/y2b/stream.ts:
SSE-поток с событиями start/log/progress/text/file/done/error, файлы
передаются как base64 (StreamFile), состояние в памяти сервера не
хранится — подходит для Railway/Render и других хостингов.
"""
# Коментарий для провери кработы git commit -am & git push
from __future__ import annotations

import base64
import json
import queue
import re
import threading
from typing import Callable, Optional

from flask import Flask, Response, jsonify, render_template, request

from y2b.ai_engine import process_text_with_ai
from y2b.exporters import build_fb2, build_pdf
from y2b.prompts import MODE_ORDER
from y2b.providers import CUSTOM_PROVIDER_KEY, get_provider_info
from y2b.text_utils import build_paragraphs, extract_video_id, sanitize_filename
from y2b.transcript import get_transcript

app = Flask(__name__)

MODE_SUFFIX = {"structured": "01", "summary": "02", "insights": "03", "questions": "04"}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _start_worker(target: Callable[[Callable[[str, dict], None]], None]) -> Response:
    """Обработка идёт в фоновом потоке, готовые SSE-события уходят клиенту.

    Ошибка обработки отправляется событием error, как в createSseStream
    веб-версии, после чего поток закрывается.
    """
    events: "queue.Queue[Optional[str]]" = queue.Queue()

    def run() -> None:
        def send(event: str, data: dict) -> None:
            events.put(_sse(event, data))

        try:
            target(send)
        except Exception as exc:
            events.put(_sse("error", {"message": str(exc)}))
        finally:
            events.put(None)

    threading.Thread(target=run, daemon=True).start()

    def generate():
        while True:
            item = events.get()
            if item is None:
                return
            yield item

    return Response(generate(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    })


@app.get("/")
def index() -> str:
    return render_template("index.html")


@app.post("/api/convert-stream")
def convert_stream():
    body = request.get_json(silent=True) or {}
    url = (body.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Пожалуйста, введите ссылку на видео!"}), 400
    video_id = extract_video_id(url)
    if not video_id:
        return jsonify({"error": "Не удалось распознать ID видео в ссылке."}), 400
    fmt = body.get("format") if body.get("format") in ("pdf", "both") else "fb2"
    title = (body.get("title") or "").strip() or f"YouTube_Video_{video_id}"

    def handler(send: Callable[[str, dict], None]) -> None:
        def log(message: str) -> None:
            send("log", {"message": message})

        def progress(value: int, text: str) -> None:
            send("progress", {"value": value, "text": text})

        send("start", {"title": title, "videoId": video_id})
        log("--- Начало конвертации ---")
        log(f"ID видео: {video_id}")
        progress(5, "Получаю список субтитров...")

        result = get_transcript(video_id, log, lambda p, t: send(
            "progress", {"value": min(p, 60), "text": t}))

        transcript = result.get("transcript")
        lang = result.get("lang")
        if not transcript or not lang:
            error = result.get("error") or "Субтитры для этого видео недоступны."
            log(f"❌ {error}")
            send("error", {"message": error})
            return

        progress(60, "Обрабатываю текст...")
        log("⏳ Обрабатываю текст...")

        paragraphs = build_paragraphs(transcript)
        if not paragraphs:
            error = "Не удалось собрать осмысленный текст из субтитров."
            log(f"❌ {error}")
            send("error", {"message": error})
            return

        log(f"✅ Текст обработан: {len(paragraphs)} абзацев. Язык: {lang}")

        # Полный текст передаётся клиенту для последующей ИИ-обработки
        send("text", {"text": "\n".join(paragraphs), "lang": lang})

        progress(75, "Сохраняю файлы...")

        safe_title = sanitize_filename(title)
        files: list[dict] = []

        if fmt in ("fb2", "both"):
            fb2 = build_fb2(paragraphs, title, lang)
            files.append({
                "name": f"{safe_title}.fb2",
                "kind": "fb2",
                "data": base64.b64encode(fb2.encode("utf-8")).decode("ascii"),
                "contentType": "application/xml",
            })
            log(f"✅ Готово: {safe_title}.fb2")
        if fmt in ("pdf", "both"):
            try:
                pdf = build_pdf(paragraphs, title)
                files.append({
                    "name": f"{safe_title}.pdf",
                    "kind": "pdf",
                    "data": base64.b64encode(pdf).decode("ascii"),
                    "contentType": "application/pdf",
                })
                log(f"✅ Готово: {safe_title}.pdf")
            except Exception:
                log("⚠️ Не удалось создать PDF. FB2 доступен для скачивания.")

        for f in files:
            send("file", {**f, "source": "convert"})

        progress(100, "✅ Готово!")
        log("🎉 Конвертация успешно завершена!")
        log("📁 Файлы готовы к скачиванию ниже.")
        send("done", {"title": title, "lang": lang, "fileCount": len(files)})

    return _start_worker(handler)


@app.post("/api/ai-stream")
def ai_stream():
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Нет текста для обработки. Сначала выполните конвертацию."}), 400
    api_key = (body.get("apiKey") or "").strip()
    if not api_key:
        return jsonify({"error": "Пожалуйста, введите API-ключ!"}), 400
    modes = [m for m in (body.get("modes") or []) if m in MODE_ORDER]
    if not modes:
        return jsonify({"error": "Выберите хотя бы один режим обработки!"}), 400

    provider_key = (body.get("provider") or "openrouter").strip()
    custom_provider: Optional[dict] = None
    if provider_key == CUSTOM_PROVIDER_KEY:
        cp = body.get("customProvider") or {}
        custom_provider = {
            "name": cp.get("name") or "Свой провайдер",
            "base_url": (cp.get("base_url") or "").strip(),
            "models": [m for m in (cp.get("models") or []) if m],
            "get_key_url": cp.get("get_key_url") or "",
            "hint": cp.get("hint") or "",
        }
        if not custom_provider["base_url"]:
            return jsonify({"error": "Не указан Base URL для своего провайдера."}), 400

    model = (body.get("model") or "").strip() or ((custom_provider or {}).get("models") or [""])[0]
    fmt = body.get("format") if body.get("format") in ("pdf", "both") else "fb2"
    title = (body.get("title") or "Книга").strip()
    lang = body.get("lang") or "ru"

    def handler(send: Callable[[str, dict], None]) -> None:
        def log(message: str) -> None:
            send("log", {"message": message})

        def progress(value: int, text_p: str) -> None:
            send("progress", {"value": value, "text": text_p})

        provider_name = get_provider_info(provider_key, custom_provider)["name"]
        log("--- Начало обработки ИИ ---")
        log(f"Провайдер: {provider_name}")
        log(f"Модель: {model}")
        log(f"Выбрано режимов: {len(modes)}")

        results = process_text_with_ai(
            provider_key, api_key, model, modes, text, title, lang,
            custom_provider=custom_provider, on_log=log, on_progress=progress,
        )

        safe_title = sanitize_filename(title)
        for item in results:
            mode, mode_text = item["mode"], item["text"]
            paragraphs = [p.strip() for p in re.split(r"\n{2,}", mode_text) if p.strip()]
            base = f"{safe_title}_{MODE_SUFFIX[mode]}"

            if fmt in ("fb2", "both"):
                fb2 = build_fb2(paragraphs, f"{title} — {mode}", lang)
                send("file", {
                    "name": f"{base}.fb2",
                    "kind": "fb2",
                    "source": "ai",
                    "data": base64.b64encode(fb2.encode("utf-8")).decode("ascii"),
                    "contentType": "application/xml",
                })
                log(f"✅ Сохранено: {base}.fb2")
            if fmt in ("pdf", "both"):
                try:
                    pdf = build_pdf(paragraphs, f"{title} — {mode}")
                    send("file", {
                        "name": f"{base}.pdf",
                        "kind": "pdf",
                        "source": "ai",
                        "data": base64.b64encode(pdf).decode("ascii"),
                        "contentType": "application/pdf",
                    })
                    log(f"✅ Сохранено: {base}.pdf")
                except Exception:
                    log(f"⚠️ PDF для режима {mode} не создан.")

        progress(100, "✅ Все режимы завершены!")
        log("")
        log(f"🎉 Обработка ИИ завершена! Обработано режимов: {len(results)}/{len(modes)}")
        send("done", {"fileCount": len(results) * (2 if fmt == "both" else 1)})

    return _start_worker(handler)


if __name__ == "__main__":
    import os

    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
