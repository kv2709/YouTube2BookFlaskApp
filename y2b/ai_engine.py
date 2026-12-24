"""ИИ-обработка текста через OpenAI-совместимые API.

Порт src/lib/y2b/ai.ts (исходники — core/ai_engine.py, core/providers.py,
core/prompts.py).
"""
from __future__ import annotations

import time
from typing import Callable, List, Optional

import requests

from .providers import (
    CUSTOM_PROVIDER_KEY,
    get_models_for_provider,
    get_provider_info,
)
from .prompts import MODE_NAMES, PROMPTS
from .text_utils import split_text_for_ai

Logger = Callable[[str], None]
ProgressFn = Callable[[int, str], None]

REQUEST_TIMEOUT = 300  # 5 минут на ответ модели


def _chat_completion(api_key: str, base_url: str, model: str,
                     system_prompt: str, user_prompt: str,
                     temperature: float = 0.3) -> str:
    res = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            # OpenRouter рекомендует заголовки приложения
            "HTTP-Referer": "https://youtube2book.app",
            "X-Title": "YouTube2Book Web",
        },
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
        },
        timeout=REQUEST_TIMEOUT,
    )
    if not res.ok:
        body = res.text[:300]
        raise RuntimeError(f"HTTP {res.status_code}: {body}")
    data = res.json()
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
    content = (content or "").strip()
    if not content:
        raise RuntimeError("Пустой ответ от модели")
    return content


def _classify_error(e: Exception) -> None:
    """Критические коды прерывают обработку, остальные — повод попробовать
    следующую модель."""
    s = str(e)
    if "402" in s or "Insufficient Balance" in s:
        raise RuntimeError(
            "На балансе аккаунта НЕТ СРЕДСТВ (ошибка 402).\n"
            "DeepSeek API платный (предоплата). Варианты:\n"
            "1) Переключите провайдера на OpenRouter (бесплатно, карта не нужна)\n"
            "2) Пополните баланс DeepSeek на странице Top up"
        ) from e
    if "401" in s or "Unauthorized" in s or "invalid_api_key" in s:
        raise RuntimeError(
            "Неверный API-ключ. Проверьте ключ и что провайдер выбран верно."
        ) from e


class _CriticalAiError(RuntimeError):
    pass


def process_text_with_ai(provider_key: str, api_key: str, model: str,
                         selected_modes: List[str], text: str, title: str,
                         lang: str, custom_provider: Optional[dict] = None,
                         on_log: Optional[Logger] = None,
                         on_progress: Optional[ProgressFn] = None) -> List[dict]:
    """Главная функция ИИ-обработки. Возвращает [{'mode', 'text'}, ...];
    файлы формирует вызывающая сторона."""
    source_lang = "русском" if lang == "ru" else "английском"
    n_modes = len(selected_modes)

    if provider_key == CUSTOM_PROVIDER_KEY:
        base_url = get_provider_info(provider_key, custom_provider)["base_url"]
        if not base_url:
            raise RuntimeError("Не указан Base URL для своего провайдера.")
        others = [m for m in get_models_for_provider(provider_key, custom_provider)
                  if m and m != model]
        candidates = [model] + others
    else:
        base_url = get_provider_info(provider_key)["base_url"]
        others = [m for m in get_models_for_provider(provider_key) if m != model]
        candidates = [model] + others

    results: List[dict] = []

    for mode_idx, mode in enumerate(selected_modes):
        mode_num = mode_idx + 1
        system_prompt = PROMPTS[mode]
        user_prompt = (
            f"Исходный язык текста: {source_lang}.\n"
            f"Язык ответа: русский.\n"
            f"Текст для обработки:\n{text}"
        )

        if on_log:
            on_log("")
            on_log("==================================================")
            on_log(f"📋 Режим {mode_num}/{n_modes}: {MODE_NAMES[mode]}")
            on_log("==================================================")

        base_progress = round(100 * mode_idx / n_modes)
        end_progress = round(100 * (mode_idx + 1) / n_modes)

        def set_mode_progress(pct: int, msg: str) -> None:
            overall = base_progress + round((end_progress - base_progress) * pct / 100)
            if on_progress:
                on_progress(overall, f"[{mode_num}/{n_modes}] {msg}")

        set_mode_progress(5, "Подготовка...")

        result_text: Optional[str] = None
        last_err: Optional[Exception] = None

        for m in candidates:
            try:
                set_mode_progress(10, f"Запрос к {m}...")
                if on_log:
                    on_log(f"⏳ Модель: {m}")

                if len(text) > 80000:
                    if on_log:
                        on_log(f"⚠️ Текст длинный ({len(text)} симв.), разбиваю на части...")
                    parts = split_text_for_ai(text, 80000)
                    combined: List[str] = []
                    for i, part in enumerate(parts):
                        set_mode_progress(10 + round(60 * i / len(parts)),
                                          f"Часть {i + 1}/{len(parts)}...")
                        pu = (
                            f"Исходный язык текста: {source_lang}.\n"
                            f"Язык ответа: русский.\n"
                            f"Текст для обработки (часть {i + 1} из {len(parts)}):\n{part}"
                        )
                        combined.append(_chat_completion(api_key, base_url, m,
                                                         system_prompt, pu))
                        time.sleep(1)
                    result_text = "\n---\n".join(combined)
                else:
                    result_text = _chat_completion(api_key, base_url, m,
                                                   system_prompt, user_prompt)

                if on_log:
                    on_log(f"✅ Успех с моделью: {m}")
                break
            except Exception as e:
                try:
                    _classify_error(e)  # критические коды прерывают обработку
                except RuntimeError as critical:
                    raise _CriticalAiError(str(critical)) from e
                last_err = e
                name = type(e).__name__
                if on_log:
                    on_log(f"⚠️ Модель {m} не сработала ({name}), пробую следующую...")
                time.sleep(1)

        if result_text is None:
            msg = str(last_err) if last_err else "неизвестная ошибка"
            raise RuntimeError(f"Ни одна модель не ответила. Последняя ошибка: {msg}")

        results.append({"mode": mode, "text": result_text})
        set_mode_progress(100, f"Готово ({MODE_NAMES[mode]})")
        if on_log:
            on_log(f"✅ Режим {mode_num} завершён.")

    return results
