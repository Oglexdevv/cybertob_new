from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Optional, AsyncGenerator, List
import asyncio
import json
import time
from queue import Empty

from backend.core.brain import generate_response, generate_response_stream, determine_source
from backend.core.auth import verify_token
from backend.core.api_keys import authenticate_api_key
from backend.core.memory import (
    get_recent_history,
    list_memory_items,
    delete_memory_item,
    clear_memory,
    update_user_message,
)
from backend.core.audit import audit_event
from backend.core.feedback import (
    delete_feedback,
    list_feedback,
    save_feedback,
)
from backend.core.conversations import (
    archive_conversation,
    create_conversation,
    delete_all_conversations,
    delete_conversation,
    ensure_default_conversation,
    get_conversation,
    get_conversation_message,
    get_conversation_messages,
    get_latest_answer_meta,
    get_regeneration_parts,
    list_conversations,
    pin_conversation,
    rename_conversation,
)
from backend.core.quotas import (
    get_message_usage,
    normalize_utc_offset,
    release_message,
    reserve_message,
)
from backend.core.rate_limiter import check_chat_rate_limit
from backend.core.request_queue import get_queue, RequestStatus, QueuedRequest
from backend.core.models import list_installed_models, model_is_allowed
from backend.core.model_tiers import DEFAULT_TIER, get_tier, list_tiers
from backend.core.personas import DEFAULT_PERSONA, get_persona, list_personas
from backend.core.config import (
    AI_MODE,
    DEFAULT_PERSONA as CONFIG_DEFAULT_PERSONA,
    LOCAL_ONLY_MODE_ENABLED,
    MAX_PENDING_REQUESTS_GLOBAL,
    MAX_PENDING_REQUESTS_PER_USER,
    MODEL_PICKER_ENABLED,
    MODEL_TIERS_ENABLED,
    OLLAMA_MODEL,
    PERSONAS_ENABLED,
    REQUIRE_2FA,
)
from backend.core.totp import get_user_totp_status

router = APIRouter()


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: Optional[int] = Field(None, gt=0)
    regenerate_from_message_id: Optional[int] = Field(None, gt=0)
    model: Optional[str] = Field(None, max_length=100)
    tier: Optional[str] = Field(None, max_length=20)
    persona: Optional[str] = Field(None, max_length=30)
    local_only: bool = False


class ConversationCreateRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=100)


class ConversationRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class MessageEditRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class FeedbackRequest(BaseModel):
    rating: int
    note: str = Field("", max_length=1000)
    consent: bool = False


class QueueStatusResponse(BaseModel):
    request_id: str
    status: str
    position: int
    estimated_wait_seconds: int
    message: str


def _authenticate(authorization: str, allow_api_key: bool = False) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing token")
    try:
        token = authorization.split(" ")[1]
    except IndexError:
        raise HTTPException(status_code=401, detail="Invalid token format")

    user_id = verify_token(token)
    if user_id:
        return user_id

    # Personal API keys are intentionally accepted only by the routes that
    # opt in below. Account management and the admin console call their own
    # authentication and therefore reject a key even if it is valid.
    if allow_api_key:
        api_user = authenticate_api_key(token)
        if api_user:
            return api_user

    raise HTTPException(status_code=401, detail="Invalid or expired token")


def _authenticate_and_rate_limit(authorization: str, allow_api_key: bool = False):
    user_id = _authenticate(authorization, allow_api_key=allow_api_key)
    if not check_chat_rate_limit(user_id):
        raise HTTPException(
            status_code=429,
            detail="You're sending messages too quickly. Please slow down.",
        )
    return user_id


def _require_queue_room(queue, user_id: str) -> None:
    """Stop one account, or the whole instance, from filling the queue."""
    # The instance-wide cap is checked first. At this size the wait is
    # already hours, so a clear "busy" answer is kinder than a number.
    if MAX_PENDING_REQUESTS_GLOBAL > 0:
        info = queue.get_queue_info()
        if int(info.get("queued", 0)) >= MAX_PENDING_REQUESTS_GLOBAL:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Cybertob is busy right now — a lot of questions are "
                    "waiting. Please try again in a few minutes."
                ),
                headers={"Retry-After": "120"},
            )

    if MAX_PENDING_REQUESTS_PER_USER <= 0:
        return
    pending = [
        status
        for status in queue.get_user_status(user_id)
        if status.get("status")
        in (RequestStatus.QUEUED.value, RequestStatus.PROCESSING.value)
    ]
    if len(pending) >= MAX_PENDING_REQUESTS_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=(
                f"You already have {len(pending)} messages waiting. "
                "Please wait for one of them to finish before sending more."
            ),
            headers={"Retry-After": "10"},
        )


def _client_utc_offset(http_request: Request) -> int:
    """The browser's UTC offset in minutes, validated to the real range.

    `new Date().getTimezoneOffset()` returns minutes *behind* UTC
    (UTC-5 -> 300), so the frontend sends its negation. A missing or
    malformed header means UTC, never an error: the quota still works.
    """
    return normalize_utc_offset(
        http_request.headers.get("x-client-utc-offset")
    )


def _require_message_quota(user_id: str, utc_offset_minutes: int = 0) -> dict:
    """Claim one daily message slot or explain which limit was reached."""
    allowed, usage = reserve_message(user_id, utc_offset_minutes)
    if allowed:
        return usage
    if usage.get("blocked_by") == "global":
        detail = (
            "Cybertob has reached its shared daily message limit. "
            "The shared limit resets at 00:00 UTC."
        )
    else:
        detail = (
            f"You have used all {usage['limit']} messages for today. "
            "Your limit resets at midnight your time."
        )
    raise HTTPException(
        status_code=429,
        detail=detail,
        headers={
            "Retry-After": str(usage.get("reset_after_seconds", 3600)),
            "X-Quota-Limit": str(usage.get("limit", 0)),
            "X-Quota-Remaining": str(usage.get("remaining") or 0),
        },
    )


def _resolve_chat_options(request: ChatRequest) -> dict:
    """Validate the per-turn options at the API edge.

    The browser sends allowlisted ids, never prompt text or a remote model
    name. A tier resolves to an installed local model; a persona resolves to
    a server-side tone instruction.
    """
    model = (request.model or "").strip() or None
    tier = (request.tier or "").strip().lower() or None
    persona = (request.persona or "").strip().lower() or None
    local_only = bool(request.local_only)

    if model:
        if not model_is_allowed(model):
            raise HTTPException(
                status_code=400,
                detail=(
                    "That model is not installed locally or the model picker "
                    "is disabled"
                ),
            )
    elif tier:
        tier_definition = get_tier(tier)
        if not tier_definition:
            raise HTTPException(
                status_code=400, detail="That speed option is not available"
            )
        model = tier_definition["model"]
        if not model_is_allowed(model):
            raise HTTPException(
                status_code=400,
                detail="The model for that speed option is not installed locally",
            )

    if persona and (not PERSONAS_ENABLED or not get_persona(persona)):
        raise HTTPException(
            status_code=400, detail="That conversation style is not available"
        )
    if local_only and not LOCAL_ONLY_MODE_ENABLED:
        raise HTTPException(
            status_code=400, detail="Local-only mode is not available"
        )

    return {
        "model": model,
        "tier": tier,
        "persona": persona,
        "local_only": local_only,
    }


def _enqueue(
    queue,
    user_id: str,
    message: str,
    is_streaming: bool,
    conversation_id: Optional[int] = None,
    regenerate_from_message_id: Optional[int] = None,
    model: Optional[str] = None,
    persona: Optional[str] = None,
    tier: Optional[str] = None,
    local_only: bool = False,
    utc_offset_minutes: int = 0,
) -> str:
    """Enqueue, refunding the quota slot if the queue itself rejects it."""
    try:
        return queue.enqueue(
            user_id,
            message,
            is_streaming=is_streaming,
            conversation_id=conversation_id,
            regenerate_from_message_id=regenerate_from_message_id,
            model=model,
            persona=persona,
            tier=tier,
            local_only=local_only,
        )
    except Exception:
        release_message(user_id, utc_offset_minutes)
        raise


def _resolve_chat_target(request: ChatRequest, user_id: str):
    """Validate ownership before quota is consumed or work is queued."""
    regenerate_id = request.regenerate_from_message_id
    if regenerate_id is None:
        if request.conversation_id is None:
            thread = ensure_default_conversation(user_id)
        else:
            thread = get_conversation(user_id, request.conversation_id)
        if not thread:
            # A missing or cross-user ID is indistinguishable to the caller.
            raise HTTPException(status_code=404, detail="Conversation not found")
        return thread["id"], None

    if request.conversation_id is None:
        raise HTTPException(
            status_code=400,
            detail="conversation_id is required when regenerating",
        )
    if not get_conversation(user_id, request.conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")

    target = get_conversation_message(
        user_id, request.conversation_id, regenerate_id
    )
    if not target or target["role"] != "user":
        raise HTTPException(status_code=404, detail="Message not found")
    if target["content"] != request.message:
        raise HTTPException(
            status_code=409,
            detail="The original message does not match this answer",
        )
    if not get_regeneration_parts(user_id, request.conversation_id, regenerate_id):
        raise HTTPException(
            status_code=409,
            detail="Only the latest answer in a conversation can be regenerated",
        )
    return request.conversation_id, regenerate_id


@router.post("/chat")
async def chat(
    request: ChatRequest,
    http_request: Request,
    authorization: str = Header(None),
):
    """Non-streaming chat endpoint using the shared request queue."""
    user_id = _authenticate_and_rate_limit(authorization, allow_api_key=True)
    utc_offset = _client_utc_offset(http_request)
    conversation_id, regenerate_id = _resolve_chat_target(request, user_id)
    options = _resolve_chat_options(request)

    queue = get_queue()
    _require_queue_room(queue, user_id)
    _require_message_quota(user_id, utc_offset)
    request_id = _enqueue(
        queue,
        user_id,
        request.message,
        is_streaming=False,
        conversation_id=conversation_id,
        regenerate_from_message_id=regenerate_id,
        model=options["model"],
        persona=options["persona"],
        tier=options["tier"],
        local_only=options["local_only"],
        utc_offset_minutes=utc_offset,
    )

    result, source = await _wait_for_result(queue, request_id, user_id)
    status = queue.get_status_dict(request_id)
    if status and status.get("status") == RequestStatus.FAILED.value:
        raise HTTPException(status_code=500, detail=status.get("error", "Request failed"))

    meta = get_latest_answer_meta(user_id, conversation_id)
    return {
        "user_id": user_id,
        "message": request.message,
        "response": result,
        "source": meta.get("source") or source,
        "sources": meta.get("sources", []),
        "verification": meta.get("verification"),
        "follow_ups": meta.get("follow_ups", []),
        "conversation_id": conversation_id,
    }


@router.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    http_request: Request,
    authorization: str = Header(None),
):
    """Streaming chat endpoint; source arrives as a final SSE event."""
    user_id = _authenticate_and_rate_limit(authorization, allow_api_key=True)
    utc_offset = _client_utc_offset(http_request)
    conversation_id, regenerate_id = _resolve_chat_target(request, user_id)
    options = _resolve_chat_options(request)

    queue = get_queue()
    _require_queue_room(queue, user_id)
    _require_message_quota(user_id, utc_offset)
    request_id = _enqueue(
        queue,
        user_id,
        request.message,
        is_streaming=True,
        conversation_id=conversation_id,
        regenerate_from_message_id=regenerate_id,
        model=options["model"],
        persona=options["persona"],
        tier=options["tier"],
        local_only=options["local_only"],
        utc_offset_minutes=utc_offset,
    )

    async def event_stream():
        async for chunk in _stream_from_queue(queue, request_id, user_id):
            yield chunk

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/chat/models")
async def installed_chat_models(authorization: str = Header(None)):
    """Local models the current account may select; never a remote provider."""
    _authenticate(authorization, allow_api_key=True)
    return {
        "enabled": MODEL_PICKER_ENABLED,
        "default": OLLAMA_MODEL,
        "models": list_installed_models(),
    }


@router.get("/chat/options")
async def chat_options(authorization: str = Header(None)):
    """Allowlisted reply styles and speed tiers for the composer.

    Instructions and raw model names stay server-side; the browser only
    receives ids, friendly labels and descriptions.
    """
    _authenticate(authorization, allow_api_key=True)
    default_persona = (
        CONFIG_DEFAULT_PERSONA
        if get_persona(CONFIG_DEFAULT_PERSONA)
        else DEFAULT_PERSONA
    )
    return {
        "tiers": {
            "enabled": MODEL_TIERS_ENABLED,
            "default": DEFAULT_TIER,
            "options": list_tiers(),
        },
        "personas": {
            "enabled": PERSONAS_ENABLED,
            "default": default_persona,
            "options": list_personas() if PERSONAS_ENABLED else [],
        },
        "local_only": {"enabled": LOCAL_ONLY_MODE_ENABLED},
    }


@router.get("/account/usage")
async def account_usage(
    http_request: Request,
    authorization: str = Header(None),
    utc_offset: Optional[int] = None,
):
    """Today's message usage and remaining allowance for this account.

    The quota day follows the caller's local clock. The browser sends its
    offset as a header; an API client may use `?utc_offset=` instead.
    """
    user_id = _authenticate(authorization)
    offset = (
        normalize_utc_offset(utc_offset)
        if utc_offset is not None
        else _client_utc_offset(http_request)
    )
    return get_message_usage(user_id, offset)


@router.get("/chat/history")
async def chat_history(authorization: str = Header(None), limit: int = 200):
    """Legacy flat history response kept for API compatibility."""
    user_id = _authenticate(authorization)
    safe_limit = max(1, min(int(limit), 1000))
    return {"history": get_recent_history(user_id, limit=safe_limit)}


# ── Conversation threads ─────────────────────────────────────────────────

@router.get("/chat/conversations")
async def conversations(
    authorization: str = Header(None),
    q: str = "",
    limit: int = 100,
    include_archived: bool = False,
):
    user_id = _authenticate(authorization)
    return {
        "conversations": list_conversations(
            user_id, query=q, limit=limit, include_archived=include_archived
        )
    }


@router.post("/chat/conversations")
async def new_conversation(
    request: ConversationCreateRequest,
    authorization: str = Header(None),
):
    user_id = _authenticate(authorization)
    title = (request.title or "").strip() or None
    return {"conversation": create_conversation(user_id, title=title)}


@router.post("/chat/conversations/{conversation_id}/rename")
async def rename_thread(
    conversation_id: int,
    request: ConversationRenameRequest,
    authorization: str = Header(None),
):
    user_id = _authenticate(authorization)
    title = request.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    if not rename_conversation(user_id, conversation_id, title):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"conversation": get_conversation(user_id, conversation_id)}


@router.post("/chat/conversations/{conversation_id}/pin")
async def pin_thread(
    conversation_id: int,
    authorization: str = Header(None),
    pinned: bool = True,
):
    user_id = _authenticate(authorization)
    if not get_conversation(user_id, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not pin_conversation(user_id, conversation_id, pinned):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"conversation": get_conversation(user_id, conversation_id)}


@router.post("/chat/conversations/{conversation_id}/archive")
async def archive_thread(
    conversation_id: int,
    authorization: str = Header(None),
    archived: bool = True,
):
    user_id = _authenticate(authorization)
    if not get_conversation(user_id, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not archive_conversation(user_id, conversation_id, archived):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"conversation": get_conversation(user_id, conversation_id)}


@router.delete("/chat/conversations")
async def clear_all_threads(authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    queue = get_queue()
    active = [
        status
        for status in queue.get_user_status(user_id)
        if status.get("status")
        in (RequestStatus.QUEUED.value, RequestStatus.PROCESSING.value)
    ]
    if active:
        raise HTTPException(
            status_code=409,
            detail="Wait for the current answer to finish first",
        )
    try:
        removed = delete_all_conversations(user_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    from backend.core.audit import audit_event

    audit_event(
        "account.conversations_clear", username=user_id, details={"removed": removed}
    )
    return {"deleted": True, "removed": removed}


@router.get("/chat/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: int,
    authorization: str = Header(None),
    limit: int = 200,
):
    user_id = _authenticate(authorization)
    if not get_conversation(user_id, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    safe_limit = max(1, min(int(limit), 1000))
    return {
        "conversation": get_conversation(user_id, conversation_id),
        "messages": get_conversation_messages(
            user_id, conversation_id, limit=safe_limit
        ),
    }


@router.delete("/chat/conversations/{conversation_id}")
async def delete_thread(conversation_id: int, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    if not get_conversation(user_id, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")

    queue = get_queue()
    active = [
        status
        for status in queue.get_user_status(user_id)
        if status.get("conversation_id") == conversation_id
        and status.get("status")
        in (RequestStatus.QUEUED.value, RequestStatus.PROCESSING.value)
    ]
    if active:
        raise HTTPException(
            status_code=409,
            detail="Wait for this conversation's current answer to finish first",
        )

    try:
        deleted = delete_conversation(user_id, conversation_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": True, "conversation_id": conversation_id}


# ── Structured memory viewer ─────────────────────────────────────────────

@router.patch("/chat/conversations/{conversation_id}/messages/{message_id}")
async def edit_latest_user_message(
    conversation_id: int,
    message_id: int,
    request: MessageEditRequest,
    authorization: str = Header(None),
):
    """Edit the latest user turn; the client then regenerates its answer."""
    user_id = _authenticate(authorization)
    if not get_regeneration_parts(user_id, conversation_id, message_id):
        raise HTTPException(
            status_code=409,
            detail="Only the latest user message in a conversation can be edited",
        )
    text = request.message.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    if not update_user_message(user_id, conversation_id, message_id, text):
        raise HTTPException(status_code=404, detail="Message not found")
    return {
        "message": get_conversation_message(user_id, conversation_id, message_id)
    }


@router.get("/chat/conversations/{conversation_id}/feedback")
async def conversation_feedback(conversation_id: int, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    if not get_conversation(user_id, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    messages = get_conversation_messages(user_id, conversation_id, limit=1000)
    ids = [item["id"] for item in messages if item["role"] == "assistant"]
    return {"feedback": list_feedback(user_id, ids)}


@router.put("/chat/messages/{message_id}/feedback")
async def rate_answer(
    message_id: int,
    request: FeedbackRequest,
    authorization: str = Header(None),
):
    user_id = _authenticate(authorization)
    if request.rating not in (-1, 1):
        raise HTTPException(status_code=400, detail="Rating must be 1 or -1")
    if not request.consent:
        raise HTTPException(
            status_code=400,
            detail="Feedback is stored only after you opt in",
        )
    feedback = save_feedback(
        user_id,
        message_id,
        request.rating,
        note=request.note,
        consent=request.consent,
    )
    if not feedback:
        raise HTTPException(status_code=404, detail="Assistant message not found")
    return {"feedback": feedback}


@router.delete("/chat/messages/{message_id}/feedback")
async def remove_answer_feedback(message_id: int, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    if not delete_feedback(user_id, message_id):
        raise HTTPException(status_code=404, detail="Feedback not found")
    return {"deleted": True, "message_id": message_id}


# ── Structured memory viewer ─────────────────────────────────────────────

@router.get("/account/memory")
async def account_memory(authorization: str = Header(None), limit: int = 1000):
    user_id = _authenticate(authorization)
    safe_limit = max(1, min(int(limit), 5000))
    return {"memory": list_memory_items(user_id, limit=safe_limit)}


@router.delete("/account/memory/{memory_id}")
async def forget_memory(memory_id: int, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    if not delete_memory_item(user_id, memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": True, "memory_id": memory_id}


@router.delete("/account/memory")
async def forget_all_memory(authorization: str = Header(None)):
    """Forget every structured fact for the caller only.

    Chat transcripts are untouched: this clears the fact list the model is
    given about the person, which is what the Memory panel shows.
    """
    user_id = _authenticate(authorization)
    removed = clear_memory(user_id)
    audit_event(
        "account.memory_clear", username=user_id, details={"removed": removed}
    )
    return {"deleted": True, "removed": removed}


@router.get("/chat/queue/status/{request_id}")
async def queue_status(request_id: str, authorization: str = Header(None)):
    """Get current status of a queued request."""
    user_id = _authenticate_and_rate_limit(authorization)
    queue = get_queue()
    status = queue.get_status_dict(request_id)
    if not status:
        raise HTTPException(status_code=404, detail="Request not found")
    if status["user_id"] != user_id:
        raise HTTPException(status_code=403, detail="Not your request")
    return QueueStatusResponse(
        request_id=status["request_id"],
        status=status["status"],
        position=status["position"],
        estimated_wait_seconds=status["estimated_wait_seconds"],
        message=_format_status_message(status),
    )


@router.get("/chat/queue/status")
async def my_queue_status(authorization: str = Header(None)):
    """Get status of all requests for the current user."""
    user_id = _authenticate_and_rate_limit(authorization)
    queue = get_queue()
    statuses = queue.get_user_status(user_id)
    return {
        "requests": [
            QueueStatusResponse(
                request_id=s["request_id"],
                status=s["status"],
                position=s["position"],
                estimated_wait_seconds=s["estimated_wait_seconds"],
                message=_format_status_message(s),
            )
            for s in statuses
        ]
    }


@router.get("/chat/queue/events")
async def queue_events(authorization: str = Header(None)):
    """Server-Sent Events endpoint for real-time queue updates."""
    user_id = _authenticate_and_rate_limit(authorization)
    queue = get_queue()

    async def event_generator():
        sub_queue = queue.subscribe(user_id)
        try:
            info = queue.get_queue_info()
            yield f"data: {json.dumps({'type': 'queue_info', **info})}\n\n"
            while True:
                try:
                    status = await asyncio.wait_for(sub_queue.get(), timeout=30.0)
                    yield f"data: {json.dumps({'type': 'status', **status})}\n\n"
                except asyncio.TimeoutError:
                    yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
        finally:
            queue.unsubscribe(user_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _wait_for_result(queue, request_id: str, user_id: str):
    """Wait for a non-streaming request to complete."""
    max_wait = 300
    poll_interval = 0.5
    while max_wait > 0:
        status = queue.get_status_dict(request_id)
        if not status:
            raise HTTPException(status_code=404, detail="Request not found")
        if status["status"] == RequestStatus.COMPLETED.value:
            request = queue._requests.get(request_id)
            if request:
                result_parts = []
                while True:
                    try:
                        chunk = request.result_queue.get_nowait()
                        if isinstance(chunk, tuple) and len(chunk) == 2:
                            return chunk[0], chunk[1]
                        if chunk == "__STREAM_COMPLETE__":
                            break
                        if isinstance(chunk, str) and chunk.startswith("__ERROR__:"):
                            raise HTTPException(status_code=500, detail=chunk[10:])
                        result_parts.append(chunk)
                    except Exception:
                        break
                return "".join(result_parts), "chat"
            return "", "chat"
        if status["status"] in (RequestStatus.FAILED.value, RequestStatus.CANCELLED.value):
            raise HTTPException(status_code=500, detail=status.get("error", "Request failed"))
        await asyncio.sleep(poll_interval)
        max_wait -= poll_interval
    raise HTTPException(status_code=504, detail="Request timed out")


# The browser keeps a single SSE connection open for the whole answer.
# Cloudflare closes an origin response that sends nothing for about 100
# seconds, and a local model can think for a while before its first token
# (especially Deep, or the first question after the model is loaded). A
# small comment frame every 15 seconds keeps the connection alive without
# showing anything in the chat. If the queue goes completely silent for
# far longer than any single model call is allowed to take, the browser
# gets an honest error instead of an endless spinner.
_STREAM_CHUNK_WAIT_SECONDS = 15.0
_STREAM_MAX_SILENCE_SECONDS = 150.0


def _sse_error(message: str) -> str:
    return f"data: {json.dumps({'type': 'error', 'message': message})}\n\n"


def _sse_heartbeat() -> str:
    return f"data: {json.dumps({'type': 'heartbeat'})}\n\n"


async def _stream_from_queue(
    queue,
    request_id: str,
    user_id: str
) -> AsyncGenerator[str, None]:
    """Stream chunks from a queued streaming request.

    Chunks are polled with `get_nowait` instead of `run_in_executor(...get)`.
    The executor form left one blocked thread behind for every idle period,
    which is exactly what a long queue or a slow first token produces.
    """
    last_status_time = 0
    while True:
        status = queue.get_status_dict(request_id)
        if not status:
            break
        if status["status"] == RequestStatus.QUEUED.value:
            await asyncio.sleep(0.5)
            now = time.time()
            if now - last_status_time > 2.0:
                yield f"data: {json.dumps({'type': 'status', **status})}\n\n"
                last_status_time = now
        else:
            break

    source_sent = False
    silent_for = 0.0
    # Poll in short slices so a chunk is picked up quickly without leaving
    # a blocked executor thread behind on every idle period.
    poll_seconds = max(0.01, min(0.25, _STREAM_CHUNK_WAIT_SECONDS / 4))
    while True:
        request = queue._requests.get(request_id)
        if not request:
            yield _sse_error("This answer is no longer available. Please ask again.")
            break

        chunk = None
        got_chunk = False
        waited = 0.0
        while waited < _STREAM_CHUNK_WAIT_SECONDS:
            try:
                chunk = request.chunk_queue.get_nowait()
                got_chunk = True
                break
            except Empty:
                await asyncio.sleep(poll_seconds)
                waited += poll_seconds

        if not got_chunk:
            silent_for += _STREAM_CHUNK_WAIT_SECONDS
            status = queue.get_status_dict(request_id)
            if not status or status.get("status") in (
                RequestStatus.FAILED.value,
                RequestStatus.CANCELLED.value,
            ):
                yield _sse_error(
                    "The answer stopped before it finished. Please try again."
                )
                break
            if silent_for >= _STREAM_MAX_SILENCE_SECONDS:
                yield _sse_error(
                    "The model is taking too long to answer. Please try again "
                    "with a shorter question."
                )
                break
            yield _sse_heartbeat()
            continue
        silent_for = 0.0

        if chunk is None or chunk == "__STREAM_COMPLETE__":
            if not source_sent:
                yield f"data: {json.dumps({'type': 'source', 'source': 'chat'})}\n\n"
            break
        if isinstance(chunk, tuple) and len(chunk) == 2 and chunk[0] == "__SOURCE__":
            source = chunk[1]
            yield f"data: {json.dumps({'type': 'source', 'source': source})}\n\n"
            source_sent = True
            continue
        if isinstance(chunk, tuple) and len(chunk) == 2 and chunk[0] == "__DONE__":
            payload = {"type": "done"}
            payload.update(chunk[1])
            yield f"data: {json.dumps(payload)}\n\n"
            continue
        if isinstance(chunk, str) and chunk.startswith("__ERROR__:"):
            yield _sse_error(chunk[10:])
            break

        from backend.core.brain import _apply_output_filter_stream
        filtered_chunk = _apply_output_filter_stream(chunk)
        yield f"data: {json.dumps({'type': 'chunk', 'content': filtered_chunk})}\n\n"


def _format_status_message(status: dict) -> str:
    """Format a human-readable status message."""
    s = status["status"]
    pos = status["position"]
    wait = status["estimated_wait_seconds"]
    if s in ("waiting", "queued"):
        if pos <= 0:
            return "Waiting for previous requests to complete..."
        elif pos == 1:
            return "You're next! Generating response..."
        else:
            mins = wait // 60
            secs = wait % 60
            if mins > 0:
                return f"{pos} people ahead of you. Estimated wait: {mins}m {secs}s"
            return f"{pos} people ahead of you. Estimated wait: {secs}s"
    elif s == "processing":
        return "Generating response..."
    elif s == "completed":
        return "Response ready"
    elif s == "failed":
        return f"Error: {status.get('error', 'Unknown error')}"
    elif s == "cancelled":
        return "Request cancelled"
    return "Unknown status"


@router.get("/chat/queue/info")
async def queue_info(authorization: str = Header(None)):
    """Aggregate queue statistics; no message or thread data is exposed."""
    _authenticate(authorization)
    queue = get_queue()
    return queue.get_queue_info()


# ── OpenAI-compatible /v1/models endpoint ──────────────────────────────────

class ModelInfo(BaseModel):
    id: str
    object: str = "model"
    created: int
    owned_by: str = "cybertob"


class ModelsResponse(BaseModel):
    object: str = "list"
    data: List[ModelInfo]


@router.get("/v1/models", response_model=ModelsResponse)
async def list_models(authorization: str = Header(None)):
    """Return the currently configured model(s) to a signed-in caller."""
    _authenticate(authorization, allow_api_key=True)
    created = int(time.time())
    if AI_MODE == "ollama_tools" or AI_MODE == "ollama":
        model_id = OLLAMA_MODEL
    else:
        model_id = "cybertob-offline-rules"
    return ModelsResponse(
        data=[ModelInfo(id=model_id, created=created, owned_by="cybertob")]
    )
