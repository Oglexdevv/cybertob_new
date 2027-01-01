"""Installed-model discovery for the optional local model picker."""

import httpx

from backend.core.config import MODEL_PICKER_ENABLED, OLLAMA_MODEL, OLLAMA_URL
from backend.core.logger import log


def list_installed_models() -> list:
    """Return only models installed in the local Ollama instance.

    No model name from the browser is passed to a remote provider. If the
    picker is disabled or Ollama cannot be reached, only the configured
    default is offered.
    """
    if not MODEL_PICKER_ENABLED:
        return [OLLAMA_MODEL]
    try:
        response = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3.0)
        response.raise_for_status()
        names = sorted(
            {
                str(item.get("name", "")).strip()
                for item in response.json().get("models", [])
                if str(item.get("name", "")).strip()
            }
        )
    except Exception as exc:
        log(f"Installed-model discovery failed: {type(exc).__name__}", level="warning")
        names = []
    if OLLAMA_MODEL not in names:
        names.append(OLLAMA_MODEL)
    return sorted(names)


def model_is_allowed(model: str) -> bool:
    if not model or model == OLLAMA_MODEL:
        return True
    if not MODEL_PICKER_ENABLED:
        return False
    return model in list_installed_models()
