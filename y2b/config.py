"""Настройки по умолчанию. Порт core/config.py исходного репозитория:
словарь настроек работает и для веб-интерфейса (значения приходят из запроса).
"""
from __future__ import annotations

from typing import Optional

from .providers import DEFAULT_CUSTOM_PROVIDER

DEFAULT_CONFIG: dict = {
    "provider": "openrouter",
    "api_key": "",
    "model": "openrouter/free",
    "custom_provider": dict(DEFAULT_CUSTOM_PROVIDER),
    "modes": {
        "structured": True,
        "summary": False,
        "insights": False,
        "questions": False,
    },
    "output_format": "fb2",
    "translate": True,
}


def merged_config(overrides: Optional[dict]) -> dict:
    """Значения из запроса поверх значений по умолчанию (без вложенных мутаций)."""
    config = {**DEFAULT_CONFIG, "modes": dict(DEFAULT_CONFIG["modes"]),
              "custom_provider": dict(DEFAULT_CONFIG["custom_provider"])}
    if not overrides:
        return config
    for key, value in overrides.items():
        if key == "modes" and isinstance(value, dict):
            config["modes"].update(value)
        elif key == "custom_provider" and isinstance(value, dict):
            config["custom_provider"].update(value)
        else:
            config[key] = value
    return config
