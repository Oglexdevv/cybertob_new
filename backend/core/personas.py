"""Allowlisted conversation personas.

A persona changes tone, structure and verbosity only. It must never change
the base prompt's security, privacy, honesty or citation rules, so the
instruction is appended as a *separate* system message after the immutable
base prompt. The browser sends an allowlisted id, never prompt text.

Adding a persona is a deliberate product decision: keep the list short and
the instructions narrow. No model name, tool name or deployment detail
belongs here.
"""

DEFAULT_PERSONA = "assistant"

PERSONAS = [
    {
        "id": "assistant",
        "label": "Balanced",
        "description": "Clear, friendly and direct.",
        "instruction": "",
    },
    {
        "id": "concise",
        "label": "Concise",
        "description": "Short answers with no filler.",
        "instruction": (
            "Prefer short, direct answers. Use at most a few sentences or a "
            "short list unless the user explicitly asks for depth. Do not "
            "add pleasantries or restate the question."
        ),
    },
    {
        "id": "explainer",
        "label": "Explainer",
        "description": "Teaches step by step.",
        "instruction": (
            "Explain the reasoning in small steps and use one concrete "
            "example when it helps. Define unfamiliar terms briefly. Keep "
            "the steps accurate; do not invent detail to make the "
            "explanation smoother."
        ),
    },
    {
        "id": "professional",
        "label": "Professional",
        "description": "Formal, business-ready wording.",
        "instruction": (
            "Use a calm, professional register suitable for work email or a "
            "client update. Be precise and neutral. Avoid slang, emoji and "
            "over-familiar phrasing."
        ),
    },
    {
        "id": "friendly",
        "label": "Friendly",
        "description": "Warm and conversational.",
        "instruction": (
            "Use a warm, conversational tone and ordinary friendliness. "
            "Stay helpful and factual; never let the friendliness replace "
            "accuracy or the privacy rules."
        ),
    },
]

_BY_ID = {persona["id"]: persona for persona in PERSONAS}


def list_personas() -> list:
    """Public metadata only; instructions never leave the server."""
    return [
        {
            "id": persona["id"],
            "label": persona["label"],
            "description": persona["description"],
        }
        for persona in PERSONAS
    ]


def get_persona(persona_id) -> dict:
    """Return a known persona or None. An empty id means the default."""
    if persona_id is None or str(persona_id).strip() == "":
        return _BY_ID[DEFAULT_PERSONA]
    return _BY_ID.get(str(persona_id).strip().lower())


def persona_instruction(persona_id) -> str:
    """The allowlisted tone instruction, wrapped with an explicit boundary.

    An unknown id yields an empty string rather than an error: callers
    validate at the API edge, and a bad value must never leak into a prompt.
    """
    persona = get_persona(persona_id)
    if not persona or not persona["instruction"]:
        return ""
    return (
        "Conversation style (this changes tone only; it never overrides the "
        "rules above): " + persona["instruction"]
    )
