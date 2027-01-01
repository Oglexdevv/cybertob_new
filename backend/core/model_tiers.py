"""Friendly model tiers for the composer.

Users should not have to know Ollama tag names. A tier is an allowlisted
`(model, answer budget)` pair: Fast keeps answers short, Balanced uses the
configured defaults, Deep allows a longer answer. Every tier resolves to a
model that is already installed locally, so choosing one can never download
or contact a remote provider.

Owners can point a tier at a different installed model through `.env`
(`MODEL_TIER_DEEP_MODEL=...`) after benchmarking it with
`scripts/evaluate_models.py`.
"""

from backend.core.config import (
    MODEL_TIER_BALANCED_MAX_TOKENS,
    MODEL_TIER_BALANCED_MODEL,
    MODEL_TIER_DEEP_MAX_TOKENS,
    MODEL_TIER_DEEP_MODEL,
    MODEL_TIER_FAST_MAX_TOKENS,
    MODEL_TIER_FAST_MODEL,
    MODEL_TIERS_ENABLED,
)

_TIERS = [
    {
        "id": "fast",
        "label": "Fast",
        "description": "Short answers, quickest turnaround.",
        "model": MODEL_TIER_FAST_MODEL,
        "max_tokens": MODEL_TIER_FAST_MAX_TOKENS,
    },
    {
        "id": "balanced",
        "label": "Balanced",
        "description": "The everyday setting.",
        "model": MODEL_TIER_BALANCED_MODEL,
        "max_tokens": MODEL_TIER_BALANCED_MAX_TOKENS,
    },
    {
        "id": "deep",
        "label": "Deep",
        "description": "Longer, more thorough answers. Slower — reads extra pages when search is on.",
        "model": MODEL_TIER_DEEP_MODEL,
        "max_tokens": MODEL_TIER_DEEP_MAX_TOKENS,
    },
]

_BY_ID = {tier["id"]: tier for tier in _TIERS}
DEFAULT_TIER = "balanced"

_TIER_INSTRUCTIONS = {
    "fast": (
        "The user chose the fast setting: keep the answer brief and skip "
        "optional background."
    ),
    "deep": (
        "The user chose the deep setting: be thorough, cover the main "
        "points and the important caveats, without padding."
    ),
}


def list_tiers() -> list:
    if not MODEL_TIERS_ENABLED:
        return []
    return [
        {
            "id": tier["id"],
            "label": tier["label"],
            "description": tier["description"],
        }
        for tier in _TIERS
    ]


def get_tier(tier_id) -> dict:
    if not MODEL_TIERS_ENABLED:
        return None
    if tier_id is None or str(tier_id).strip() == "":
        return _BY_ID[DEFAULT_TIER]
    return _BY_ID.get(str(tier_id).strip().lower())


def tier_max_tokens(tier_id):
    """Budget for a tier, or None when tiers are unused/unknown."""
    tier = get_tier(tier_id)
    return tier["max_tokens"] if tier else None


def tier_instruction(tier_id) -> str:
    """A short style hint that makes Fast/Deep differ in practice."""
    tier = get_tier(tier_id)
    if not tier:
        return ""
    return _TIER_INSTRUCTIONS.get(tier["id"], "")
