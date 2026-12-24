"""Провайдеры ИИ. Порт src/lib/y2b/ai.ts (секции PROVIDERS)."""
from __future__ import annotations

from typing import Optional

CUSTOM_PROVIDER_KEY = "own_provider"

PROVIDERS: dict[str, dict] = {
    "openrouter": {
        "name": "OpenRouter — БЕСПЛАТНО (рекомендуется)",
        "base_url": "https://openrouter.ai/api/v1",
        "models": [
            "openrouter/free",
            "nvidia/nemotron-3-ultra:free",
            "google/gemma-4-26b-a4b:free",
            "z-ai/glm-4.5-air:free",
            "deepseek/deepseek-r1:free",
            "qwen/qwen-2.5-72b-instruct:free",
        ],
        "get_key_url": "https://openrouter.ai/keys",
        "hint": "Регистрация по email, КАРТА НЕ НУЖНА. Бесплатные модели: ~50 запросов/день.",
    },
    "gemini": {
        "name": "Google Gemini — бесплатный тариф",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "models": ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-2.5-flash"],
        "get_key_url": "https://aistudio.google.com/apikey",
        "hint": "Нужен Google-аккаунт. Бесплатного лимита хватает на 3-5 видео в день.",
    },
    "deepseek": {
        "name": "DeepSeek (требует пополнения баланса!)",
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        "get_key_url": "https://platform.deepseek.com/api_keys",
        "hint": "ВНИМАНИЕ: DeepSeek API платный (предоплата). Ошибка 402 = нет денег на балансе.",
    },
}

DEFAULT_CUSTOM_PROVIDER: dict = {
    "name": "✏️ Свой провайдер (настраивается ниже)",
    "base_url": "",
    "models": [],
    "get_key_url": "",
    "hint": "Заполните поля и сохраните настройки",
}


def get_provider_info(provider_key: str, custom_provider: Optional[dict] = None) -> dict:
    if provider_key == CUSTOM_PROVIDER_KEY:
        cp = custom_provider or {}
        return {
            "name": cp.get("name") or "Свой провайдер",
            "base_url": cp.get("base_url") or "",
            "models": cp.get("models") or [],
            "get_key_url": cp.get("get_key_url") or "",
            "hint": cp.get("hint") or DEFAULT_CUSTOM_PROVIDER["hint"],
        }
    return PROVIDERS.get(provider_key, DEFAULT_CUSTOM_PROVIDER)


def get_models_for_provider(provider_key: str, custom_provider: Optional[dict] = None) -> list[str]:
    return get_provider_info(provider_key, custom_provider)["models"]
