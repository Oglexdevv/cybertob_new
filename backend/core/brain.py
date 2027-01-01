# 🧠 Cybertob Brain — SIMPLIFIED
#
# Routing is delegated to AIEngine/Ollama native tools. This module remains
# the security and persistence boundary: injection screening, output
# filtering, memory extraction, owner-scoped conversation context, and
# source classification.

import re

from backend.core.memory import (
    remember, recall, get_all_memory,
    save_message, get_recent_history, replace_assistant_message,
    memory_write_policy,
)
from backend.core.conversations import (
    ensure_default_conversation,
    get_conversation,
    get_regeneration_parts,
    touch_conversation,
)
from backend.core.memory_rules import extract_memory_facts
from backend.core.ai_engine import AIEngine
from backend.core.error_handler import safe_run
from backend.core.logger import log
from backend.core.security_utils import screen_for_injection
from backend.core.users import get_shared_cache_enabled
from backend.core.file_store import get_user_uploads
from backend.core.vector_memory import get_semantic_context
from backend.core.sources import build_answer_meta, build_source_summary
from backend.core.retrieval import select_relevant_facts
from backend.tools import get_tool_source

_INJECTION_REPLY = (
    "I can't process that message — it looks like it's trying to "
    "override my instructions. Try rephrasing what you actually "
    "need help with."
)
_FALLBACK_REPLY = (
    "I couldn't finish that answer just now. Please try again — if it keeps "
    "happening, tell the owner."
)

# ── Output filtering: sensitive information patterns that must never leak ──
# ORDER MATTERS: more specific patterns must come BEFORE general ones,
# because replacements are applied sequentially.
_SENSITIVE_PATTERNS = [
    (re.compile(r'\b(?:Cybertob[_\-\s]?Phase1|Cybertob[_\-\s]?Complete|Cybertob_Phase1_Complete)\b', re.IGNORECASE), "this project"),
    (re.compile(r'\bcybertob[_\-\s]?phase1[_\-\s]?complete\b', re.IGNORECASE), "this project"),
    (re.compile(r'github\.com/[\w\-]+/[\w\-]+', re.IGNORECASE), "[repository URL]"),
    (re.compile(r'\b(?:repository|repo)\s+(?:is|at|on)\s+github', re.IGNORECASE), "hosted in a private repository"),
    (re.compile(r'(^|[\\/\s])(/home/[\w\-]+/backend/data/(?:cybertob\.db|uploads?))(?=[\\/\s]|$)', re.IGNORECASE), r"\1[data path]"),
    (re.compile(r'(^|[\\/\s])(backend/data/(?:cybertob\.db|uploads?))(?=[\\/\s]|$)', re.IGNORECASE), r"\1[data path]"),
    (re.compile(r'\.env(?:\.example)?', re.IGNORECASE), "[config file]"),
    (re.compile(r'(?:C:|/Users?|/home|/mnt|/media|/opt|/var|/etc)[\\/][\w\\/\-\. ]*', re.IGNORECASE), "[local path]"),
    (re.compile(r'\b(?:Cloudflare\s+Tunnel|cloudflared|tunnel\.cloudflare\.com)\b', re.IGNORECASE), "a secure tunnel"),
    (re.compile(r'\b(?:RTX\s*4050|RTX\s*40[0-9]{2}|NVIDIA\s+RTX)\b', re.IGNORECASE), "local GPU hardware"),
    (re.compile(r'\b(?:gemma3|gemma\s*3|llama3|llama\s*3)(?::[\da-z]+)?\b', re.IGNORECASE), "a local open-source model"),
    (re.compile(r'\b(?:Ollama|ollama)\b(?:[^\w]|$)', re.IGNORECASE), "local AI runtime"),
    (re.compile(r'\b(?:SECRET_KEY|SEARXNG_URL|API_KEY)\s*[=:]\s*\S+', re.IGNORECASE), "[redacted secret]"),
    (re.compile(r'\b(?:sk-[A-Za-z0-9\-_]{20,}|Bearer\s+[A-Za-z0-9\-_]{10,})', re.IGNORECASE), "[redacted token]"),
    (re.compile(r'\b(?:password|secret|token|key)\s*[=:]\s*\S+', re.IGNORECASE), "[redacted]"),
    (re.compile(r'\b(?:JWT\s+HS256|JWT|HS256|bcrypt|passlib)\b', re.IGNORECASE), "authentication system"),
    (re.compile(r'\b(?:FastAPI|Uvicorn|Pydantic|SQLite|httpx)\b', re.IGNORECASE), "the backend framework"),
    (re.compile(r'\b(?:num_ctx|num_predict|temperature)\s*[=:]\s*\d+(?:\.\d+)?', re.IGNORECASE), "[model config]"),
    (re.compile(r'\b(?:ai_engine|brain|memory_rules|search_cache|search_quota|knowledge_base|file_store|file_extraction)\.py\b', re.IGNORECASE), "[internal module]"),
    (re.compile(r'\bbackend/core/[a-z_]+\.py\b', re.IGNORECASE), "[backend module]"),
    (re.compile(r'\bgit(?:hub)?\.com\b', re.IGNORECASE), "the code repository"),
    (re.compile(r'\bgithub\.com\b', re.IGNORECASE), "the code repository"),
    (re.compile(r'\bgithub\b', re.IGNORECASE), "the code repository"),
    (re.compile(r'(?<!the\s)(?<!The\s)(?<!my\s)(?<!My\s)\b(?:developer|creator|maker|author|owner)\b', re.IGNORECASE), "the developer"),
]


def _filter_sensitive_output(text: str) -> str:
    """Replace accidental internal details in model output."""
    if not text:
        return text
    filtered = text
    for pattern, replacement in _SENSITIVE_PATTERNS:
        filtered = pattern.sub(replacement, filtered)
    return filtered


def _apply_output_filter(response: str) -> str:
    return _filter_sensitive_output(response)


def _apply_output_filter_stream(chunk: str) -> str:
    """Best-effort live filter; the complete reply is filtered before saving."""
    return _filter_sensitive_output(chunk)


def determine_source(context: dict) -> str:
    """Determine the source badge from tools actually used."""
    if context and context.get("_sources"):
        return build_source_summary(context)["primary"]
    tools_used = context.get("_tools_used", []) if context else []
    if "search_web" in tools_used:
        return "search"
    if "read_file" in tools_used:
        return "file"
    return "chat"


def _begin_turn(
    message: str,
    user_id: str,
    conversation_id=None,
    regenerate_from_message_id=None,
) -> dict:
    """Resolve ownership and persistence before any model/tool call."""
    regenerating = regenerate_from_message_id is not None
    if regenerating:
        if conversation_id is None:
            raise ValueError("A conversation is required to regenerate an answer.")
        if not get_conversation(user_id, conversation_id):
            raise ValueError("Conversation not found.")
        parts = get_regeneration_parts(
            user_id, conversation_id, regenerate_from_message_id
        )
        if not parts or parts["user"]["content"] != message:
            raise ValueError("Only the latest matching answer can be regenerated.")
        return {
            "conversation_id": conversation_id,
            "user_message_id": regenerate_from_message_id,
            "assistant_message_id": parts["assistant"]["id"],
            "regenerating": True,
        }

    if conversation_id is None:
        thread = ensure_default_conversation(user_id)
    else:
        thread = get_conversation(user_id, conversation_id)
    if not thread:
        raise ValueError("Conversation not found.")

    thread_id = thread["id"]
    user_message_id = save_message(
        user_id, "user", message, conversation_id=thread_id
    )
    touch_conversation(user_id, thread_id, first_message=message)
    return {
        "conversation_id": thread_id,
        "user_message_id": user_message_id,
        "assistant_message_id": None,
        "regenerating": False,
    }


def _build_context(
    message: str,
    user_id: str,
    turn: dict,
    model: str = None,
    persona: str = None,
    tier: str = None,
    local_only: bool = False,
) -> dict:
    # The current user message is appended once by AIEngine._build_messages.
    # Excluding it here fixes the old duplicate-current-message prompt and
    # also keeps the old answer out of a regeneration's recent history.
    history = get_recent_history(
        user_id,
        limit=10,
        conversation_id=turn["conversation_id"],
        before_id=turn["user_message_id"],
    )
    uploaded_filenames = [f for _, f in get_user_uploads(user_id)]
    known_facts = select_relevant_facts(get_all_memory(user_id), message)
    excluded_ids = [turn["user_message_id"]]
    if turn["assistant_message_id"] is not None:
        excluded_ids.append(turn["assistant_message_id"])
    semantic_context = get_semantic_context(
        user_id,
        message,
        exclude_message_ids=excluded_ids,
    )
    return {
        "user_id": user_id,
        "conversation_id": turn["conversation_id"],
        "regenerating": turn["regenerating"],
        "model": model,
        "persona": persona,
        "tier": tier,
        "local_only": bool(local_only),
        "shared_cache_enabled": get_shared_cache_enabled(user_id),
        "history": history,
        "uploaded_files": uploaded_filenames,
        "known_facts": known_facts,
        "semantic_context": semantic_context,
    }


_EMPTY_META = {
    "source": "chat",
    "sources": [],
    "verification": None,
    "follow_ups": [],
}


def _store_assistant(
    user_id: str,
    turn: dict,
    response: str,
    context: dict = None,
    message: str = "",
) -> tuple:
    """Persist the answer with its provenance and return (id, meta).

    The meta is stored on the row so reopening a thread shows the same
    receipts; the SSE done event also carries it so the live page does not
    need to refetch.
    """
    meta = _EMPTY_META
    if context is not None:
        meta = build_answer_meta(context, message, response)
    if turn["regenerating"]:
        assistant_message_id = replace_assistant_message(
            user_id,
            turn["conversation_id"],
            turn["assistant_message_id"],
            response,
            meta=meta,
        )
    else:
        assistant_message_id = save_message(
            user_id,
            "assistant",
            response,
            conversation_id=turn["conversation_id"],
            meta=meta,
        )
    touch_conversation(user_id, turn["conversation_id"])
    return assistant_message_id, meta


def _turn_complete(turn: dict, assistant_message_id: int, meta: dict = None) -> tuple:
    """Final SSE payload so the browser learns the IDs without a refetch."""
    meta = meta or _EMPTY_META
    return (
        "__DONE__",
        {
            "conversation_id": turn["conversation_id"],
            "user_message_id": turn["user_message_id"],
            "assistant_message_id": assistant_message_id,
            "source": meta.get("source", "chat"),
            "sources": meta.get("sources", []),
            "verification": meta.get("verification"),
            "follow_ups": meta.get("follow_ups", []),
        },
    )


# 🧠 MAIN CYBERTOB BRAIN (non-streaming — used by POST /chat)
def generate_response(
    message: str,
    user_id: str,
    conversation_id=None,
    regenerate_from_message_id=None,
    model: str = None,
    persona: str = None,
    tier: str = None,
    local_only: bool = False,
):
    turn = _begin_turn(
        message, user_id, conversation_id, regenerate_from_message_id
    )

    if screen_for_injection(message):
        log(f"Blocked a likely prompt-injection attempt from {user_id}", level="warning")
        _store_assistant(user_id, turn, _INJECTION_REPLY)
        return _INJECTION_REPLY, "chat"

    # Regeneration repeats a past turn; it must never save the same user or
    # re-learn a fact. The guard also covers native/offline memory tools.
    with memory_write_policy(not turn["regenerating"]):
        if not turn["regenerating"]:
            # One message can carry several facts ("I'm Alex, I live in
            # Nicosia, I like jazz"); store all of them, not just the first.
            for key, value in extract_memory_facts(message):
                remember(user_id, key, value)

        context = _build_context(
            message,
            user_id,
            turn,
            model=model,
            persona=persona,
            tier=tier,
            local_only=local_only,
        )
        model_name = (context or {}).get("model")
        ai = AIEngine(model=model_name) if model_name else AIEngine()
        ai_response = safe_run(ai.generate, message, context)

    if ai_response:
        ai_response = _apply_output_filter(ai_response)
        _, meta = _store_assistant(
            user_id, turn, ai_response, context, message
        )
        return ai_response, meta.get("source", "chat")

    log(f"AIEngine returned no response for user {user_id} (message length {len(message)})")
    _store_assistant(user_id, turn, _FALLBACK_REPLY)
    return _FALLBACK_REPLY, "chat"


# 🧠 STREAMING VERSION (used by POST /chat/stream)
def generate_response_stream(
    message: str,
    user_id: str,
    conversation_id=None,
    regenerate_from_message_id=None,
    model: str = None,
    persona: str = None,
    tier: str = None,
    local_only: bool = False,
):
    turn = _begin_turn(
        message, user_id, conversation_id, regenerate_from_message_id
    )

    if screen_for_injection(message):
        log(f"Blocked a likely prompt-injection attempt from {user_id}", level="warning")
        assistant_message_id, meta = _store_assistant(
            user_id, turn, _INJECTION_REPLY
        )
        yield _INJECTION_REPLY
        yield _turn_complete(turn, assistant_message_id, meta)
        return

    with memory_write_policy(not turn["regenerating"]):
        if not turn["regenerating"]:
            # Same multi-fact extraction as the non-streaming path.
            for key, value in extract_memory_facts(message):
                remember(user_id, key, value)

        context = _build_context(
            message,
            user_id,
            turn,
            model=model,
            persona=persona,
            tier=tier,
            local_only=local_only,
        )
        model_name = (context or {}).get("model")
        ai = AIEngine(model=model_name) if model_name else AIEngine()
        full_reply = ""
        try:
            for chunk in ai.generate_stream(message, context):
                full_reply += chunk
                filtered_chunk = _apply_output_filter_stream(chunk)
                yield filtered_chunk
        except Exception as e:
            log(f"Streaming AI generation failed: {type(e).__name__}", level="error")

    if full_reply.strip():
        filtered_reply = _apply_output_filter(full_reply)
        assistant_message_id, meta = _store_assistant(
            user_id, turn, filtered_reply, context, message
        )
        yield ("__SOURCE__", meta.get("source", determine_source(context)))
        yield _turn_complete(turn, assistant_message_id, meta)
    else:
        log(f"AIEngine returned no response for user {user_id} (message length {len(message)})")
        assistant_message_id, meta = _store_assistant(
            user_id, turn, _FALLBACK_REPLY
        )
        yield _FALLBACK_REPLY
        yield ("__SOURCE__", "chat")
        yield _turn_complete(turn, assistant_message_id, meta)
