"""Read-only shared knowledge browser (Slice 4).

Every signed-in user can read answers that the fact-check marked verified
at or above the configured confidence. The raw knowledge base is global,
so this endpoint never returns unverified or low-confidence rows, and it
never returns who asked or when a specific person used it.
"""

from fastapi import APIRouter, Header, HTTPException, Request
from slowapi import Limiter

from backend.core.client_ip import get_client_ip
from backend.core.auth import verify_token
from backend.core.knowledge_base import list_knowledge_entries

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


@router.get("/knowledge/search")
@limiter.limit("60/minute")
def knowledge_search(
    request: Request,
    authorization: str = Header(None),
    q: str = "",
    limit: int = 30,
):
    _authenticate(authorization)
    entries = list_knowledge_entries(query=q, limit=limit, verified_only=True)
    return {"entries": entries, "total": len(entries)}
