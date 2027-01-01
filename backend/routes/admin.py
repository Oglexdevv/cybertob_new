"""Administrator console API (Slice 4).

Every route re-reads the caller's role from the database. A role is never
trusted from the access token, so demoting an administrator takes effect on
the next request even while an old token is still valid.

The console is deliberately small: overview, account roles, session
revocation, invites, shared knowledge cleanup and the audit trail. Account
deletion stays an owner-side script (`scripts/delete_account.py`) because it
removes files and vector data and should be a deliberate local action.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from slowapi import Limiter

from backend.core.client_ip import get_client_ip
from backend.core.audit import AuditEventType, audit_event, get_audit_events
from backend.core.auth import revoke_all_refresh_tokens, verify_token
from backend.core.config import (
    GLOBAL_DAILY_MESSAGE_LIMIT,
    SEARCH_DAILY_LIMIT,
    USER_DAILY_MESSAGE_LIMIT,
)
from backend.core.db import get_connection
from backend.core.quotas import instance_messages_today
from backend.core.request_queue import get_queue
from backend.core.search_quota import get_today_count
from backend.core.invites import (
    create_invite,
    list_invites,
    revoke_invite_by_id,
)
from backend.core.knowledge_base import (
    count_knowledge_entries,
    delete_knowledge_entry,
    list_knowledge_entries,
    purge_knowledge_base,
)
from backend.core.users import (
    ROLE_ADMIN,
    ROLE_USER,
    VALID_ROLES,
    count_admins,
    get_user_role,
    list_accounts,
    set_user_role,
)

router = APIRouter()
limiter = Limiter(key_func=get_client_ip)


def _authenticate(authorization: str) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing token")
    try:
        token = authorization.split(" ")[1]
    except IndexError:
        raise HTTPException(status_code=401, detail="Invalid token format")
    user_id = verify_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user_id


def _require_admin(authorization: str) -> str:
    user_id = _authenticate(authorization)
    if get_user_role(user_id) != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user_id


def _audit_admin(actor: str, ip: str, action: str, **details) -> None:
    payload = {"action": action}
    payload.update(details)
    audit_event(
        AuditEventType.ADMIN_ACTION,
        username=actor,
        ip=ip,
        outcome="success",
        details=payload,
        log_level="warning",
    )


def _today_utc() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _scalar(query: str, params=()) -> int:
    conn = get_connection()
    try:
        return int(conn.execute(query, params).fetchone()[0] or 0)
    finally:
        conn.close()


class RoleRequest(BaseModel):
    role: str = Field(..., pattern="^(user|admin)$")


class InviteRequest(BaseModel):
    note: str = Field("", max_length=200)
    expires_days: int | None = Field(None, ge=0, le=365)


@router.get("/admin/overview")
@limiter.limit("60/minute")
def admin_overview(request: Request, authorization: str = Header(None)):
    _require_admin(authorization)
    today = _today_utc()
    return {
        "users": _scalar("SELECT COUNT(*) FROM users"),
        "admins": count_admins(),
        "threads": _scalar("SELECT COUNT(*) FROM conversation_threads"),
        "messages": _scalar("SELECT COUNT(*) FROM conversations"),
        "uploads": _scalar("SELECT COUNT(*) FROM uploads"),
        "active_sessions": _scalar(
            "SELECT COUNT(*) FROM refresh_tokens "
            "WHERE revoked = 0 AND expires_at > datetime('now')"
        ),
        "active_api_keys": _scalar(
            "SELECT COUNT(*) FROM api_keys WHERE revoked = 0"
        ),
        "messages_today": instance_messages_today(),
        "knowledge_verified": count_knowledge_entries(verified_only=True),
        "knowledge_total": count_knowledge_entries(verified_only=False),
        "pending_invites": _scalar(
            "SELECT COUNT(*) FROM invite_codes "
            "WHERE used_at IS NULL AND revoked = 0 "
            "AND (expires_at IS NULL OR expires_at > ?)",
            (datetime.now(timezone.utc).isoformat(),),
        ),
    }


@router.get("/admin/users")
@limiter.limit("60/minute")
def admin_users(request: Request, authorization: str = Header(None)):
    _require_admin(authorization)
    accounts = list_accounts(_today_utc())
    return {"users": accounts, "total": len(accounts)}


@router.get("/admin/activity")
@limiter.limit("60/minute")
def admin_activity(request: Request, authorization: str = Header(None)):
    """Today's instance load and a per-account activity table.

    This is the owner's answer to "is the beta healthy right now?" without
    reading a database. It exposes counts and limits only: no message text,
    no uploads, no secrets and no key material.
    """
    _require_admin(authorization)
    today = _today_utc()
    accounts = list_accounts(today)
    for account in accounts:
        used = int(account.get("messages_today") or 0)
        account["daily_limit"] = USER_DAILY_MESSAGE_LIMIT
        account["remaining_today"] = (
            max(0, USER_DAILY_MESSAGE_LIMIT - used)
            if USER_DAILY_MESSAGE_LIMIT > 0
            else None
        )

    messages_today = instance_messages_today()
    try:
        queue_info = get_queue().get_queue_info()
    except RuntimeError:
        # The queue is initialized during startup. A direct route import in
        # a test or a script should still get a useful answer.
        queue_info = {
            "queued": 0,
            "processing": 0,
            "total_tracked": 0,
            "avg_processing_time": 0,
        }

    return {
        "date": today,
        "instance": {
            "messages_today": messages_today,
            "global_limit": GLOBAL_DAILY_MESSAGE_LIMIT,
            "global_remaining": (
                max(0, GLOBAL_DAILY_MESSAGE_LIMIT - messages_today)
                if GLOBAL_DAILY_MESSAGE_LIMIT > 0
                else None
            ),
            "queue_waiting": int(queue_info.get("queued", 0)),
            "queue_processing": int(queue_info.get("processing", 0)),
            "active_sessions": _scalar(
                "SELECT COUNT(*) FROM refresh_tokens "
                "WHERE revoked = 0 AND expires_at > datetime('now')"
            ),
            "active_api_keys": _scalar(
                "SELECT COUNT(*) FROM api_keys WHERE revoked = 0"
            ),
            "uploads": _scalar("SELECT COUNT(*) FROM uploads"),
            "searches_today": get_today_count(),
            "search_limit": SEARCH_DAILY_LIMIT,
        },
        "accounts": accounts,
    }


@router.post("/admin/users/{username}/role")
@limiter.limit("20/minute")
def admin_set_role(
    username: str,
    body: RoleRequest,
    request: Request,
    authorization: str = Header(None),
):
    actor = _require_admin(authorization)
    if body.role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="Unknown role")

    current = get_user_role(username)
    if current is None:
        raise HTTPException(status_code=404, detail="Account not found")

    if current == ROLE_ADMIN and body.role != ROLE_ADMIN and count_admins() <= 1:
        raise HTTPException(
            status_code=400,
            detail="This is the only administrator. Promote someone else first.",
        )

    if not set_user_role(username, body.role):
        raise HTTPException(status_code=404, detail="Account not found")

    _audit_admin(
        actor,
        get_client_ip(request),
        "role_changed",
        target=username,
        role=body.role,
    )
    return {"username": username, "role": body.role}


@router.delete("/admin/users/{username}/sessions")
@limiter.limit("20/minute")
def admin_revoke_sessions(
    username: str,
    request: Request,
    authorization: str = Header(None),
):
    actor = _require_admin(authorization)
    if get_user_role(username) is None:
        raise HTTPException(status_code=404, detail="Account not found")

    revoke_all_refresh_tokens(username)
    _audit_admin(
        actor,
        get_client_ip(request),
        "sessions_revoked",
        target=username,
    )
    return {"username": username, "revoked": True}


@router.get("/admin/invites")
@limiter.limit("60/minute")
def admin_invites(request: Request, authorization: str = Header(None)):
    _require_admin(authorization)
    return {"invites": list_invites(limit=100)}


@router.post("/admin/invites")
@limiter.limit("10/minute")
def admin_create_invite(
    body: InviteRequest,
    request: Request,
    authorization: str = Header(None),
):
    actor = _require_admin(authorization)
    code = create_invite(
        note=body.note, expires_days=body.expires_days, actor=actor
    )
    _audit_admin(
        actor,
        get_client_ip(request),
        "invite_created_via_console",
        expires_days=body.expires_days,
    )
    # Plaintext is returned once and is not stored or logged anywhere.
    return {"code": code, "message": "Save this code now; it cannot be shown again."}


@router.delete("/admin/invites/{invite_id}")
@limiter.limit("20/minute")
def admin_revoke_invite(
    invite_id: str,
    request: Request,
    authorization: str = Header(None),
):
    actor = _require_admin(authorization)
    if not revoke_invite_by_id(invite_id):
        raise HTTPException(
            status_code=404,
            detail="Invite not found, already used, or already revoked",
        )
    _audit_admin(
        actor,
        get_client_ip(request),
        "invite_revoked",
        invite_id=invite_id[:8],
    )
    return {"revoked": True, "id": invite_id[:8]}


@router.get("/admin/knowledge")
@limiter.limit("60/minute")
def admin_knowledge(
    request: Request,
    authorization: str = Header(None),
    q: str = "",
    limit: int = 100,
):
    _require_admin(authorization)
    entries = list_knowledge_entries(
        query=q, limit=limit, verified_only=False, include_personal=True
    )
    return {"entries": entries, "total": len(entries)}


@router.post("/admin/knowledge/purge")
@limiter.limit("3/minute")
def admin_purge_knowledge(request: Request, authorization: str = Header(None)):
    """Delete every shared answer.

    This is the emergency control promised to beta users: if a shared
    entry turns out to be personal, wrong or legally awkward, one action
    clears the whole knowledge base without touching anyone's private
    conversation.
    """
    actor = _require_admin(authorization)
    removed = purge_knowledge_base()
    _audit_admin(
        actor,
        get_client_ip(request),
        "knowledge_purged",
        removed=removed,
    )
    return {"purged": True, "removed": removed}


@router.delete("/admin/knowledge/{entry_id}")
@limiter.limit("20/minute")
def admin_delete_knowledge(
    entry_id: int,
    request: Request,
    authorization: str = Header(None),
):
    actor = _require_admin(authorization)
    if not delete_knowledge_entry(entry_id):
        raise HTTPException(status_code=404, detail="Knowledge entry not found")
    _audit_admin(
        actor,
        get_client_ip(request),
        "knowledge_deleted",
        entry_id=entry_id,
    )
    return {"deleted": True, "id": entry_id}


@router.get("/admin/audit")
@limiter.limit("60/minute")
def admin_audit(
    request: Request,
    authorization: str = Header(None),
    username: str = "",
    event_type: str = "",
    limit: int = 100,
    offset: int = 0,
):
    _require_admin(authorization)
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))
    events = get_audit_events(
        username=username.strip() or None,
        event_type=event_type.strip() or None,
        limit=safe_limit,
        offset=safe_offset,
    )
    return {"events": events, "limit": safe_limit, "offset": safe_offset}
