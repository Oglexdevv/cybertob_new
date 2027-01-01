"""Load editable prompts without embedding them in Python code."""

import os

from backend.core.config import SYSTEM_PROMPT_PATH

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _resolve(path: str) -> str:
    if os.path.isabs(path):
        return path
    return os.path.join(_PROJECT_ROOT, path)


def load_system_prompt() -> str:
    """Return the current system prompt from the configured text file.

    Reading on each engine construction keeps prompt edits independent of a
    code deployment. A missing/empty file fails loudly: silently falling back
    to a second hardcoded prompt would make the configured file a fiction.
    """
    path = _resolve(SYSTEM_PROMPT_PATH)
    with open(path, "r", encoding="utf-8") as handle:
        prompt = handle.read().strip()
    if not prompt:
        raise RuntimeError(f"System prompt file is empty: {path}")
    return prompt
