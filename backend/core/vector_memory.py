# 🧠 VECTOR MEMORY — Local Semantic Search
#
# Cybertob's long-term memory layer. Uses ChromaDB (local, no external
# dependencies) with embeddings from Ollama (nomic-embed-text by default).
# All data stays on the user's machine — zero external API calls for
# embeddings or storage.
#
# Architecture:
# - One ChromaDB collection per user (isolated, privacy-first)
# - Each message (user + assistant) stored as a separate document
# - Embeddings generated via Ollama's /api/embeddings endpoint
# - Semantic search retrieves relevant past context for current query
# - Integrated into AIEngine context building automatically

import os
import httpx
import asyncio
import concurrent.futures
from typing import List, Dict, Optional, Any
from datetime import datetime, timezone

import chromadb
from chromadb.config import Settings

from backend.core.config import (
    VECTOR_DB_PATH,
    EMBEDDING_MODEL,
    EMBEDDING_DIMENSIONS,
    OLLAMA_URL,
    OLLAMA_KEEP_ALIVE,
    VECTOR_SEARCH_LIMIT,
    VECTOR_CONTEXT_CHAR_BUDGET,
    VECTOR_SIMILARITY_THRESHOLD,
)
from backend.core.logger import log, text_fingerprint

# Global client instance (initialized on first use)
_chroma_client = None
_collection_cache = {}  # user_id -> collection

# Thread pool for running async code in sync contexts (avoids event loop conflicts)
_async_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="vector_memory")


def _run_async(coro):
    """Run an async coroutine in a separate thread with its own event loop.
    This avoids 'event loop already running' errors when called from sync contexts
    that are already inside an async event loop (like the request queue worker)."""
    future = _async_executor.submit(lambda: asyncio.run(coro))
    return future.result()


def _get_chroma_client():
    """Get or create the ChromaDB persistent client."""
    global _chroma_client
    if _chroma_client is None:
        os.makedirs(VECTOR_DB_PATH, exist_ok=True)
        _chroma_client = chromadb.PersistentClient(
            path=VECTOR_DB_PATH,
            settings=Settings(
                anonymized_telemetry=False,
                allow_reset=True,
            ),
        )
        log(f"ChromaDB initialized at {VECTOR_DB_PATH}")
    return _chroma_client


def _get_user_collection(user_id: str):
    """Get or create a ChromaDB collection for a specific user.
    Each user gets their own isolated collection for privacy."""
    if user_id not in _collection_cache:
        client = _get_chroma_client()
        safe_name = f"user_{user_id.replace('-', '_').replace('.', '_')}"
        _collection_cache[user_id] = client.get_or_create_collection(
            name=safe_name,
            metadata={"user_id": user_id, "created_at": datetime.now(timezone.utc).isoformat()},
        )
    return _collection_cache[user_id]


async def generate_embedding(text: str) -> List[float]:
    """Generate embedding for text using Ollama's embedding endpoint.
    Uses the configured EMBEDDING_MODEL (default: nomic-embed-text)."""
    payload = {
        "model": EMBEDDING_MODEL,
        "prompt": text,
        # Keeping the small embedding model resident avoids a 10-15 s
        # reload every time one turn stores or recalls a memory.
        "keep_alive": OLLAMA_KEEP_ALIVE,
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(f"{OLLAMA_URL}/api/embeddings", json=payload)
            response.raise_for_status()
            data = response.json()
            embedding = data.get("embedding", [])
            if not embedding:
                # Never put private message text in the log, even as a prefix.
                log(
                    "Empty embedding returned "
                    f"(length={len(text)}, fingerprint={text_fingerprint(text)})",
                    level="warning",
                )
                return [0.0] * EMBEDDING_DIMENSIONS
            if len(embedding) != EMBEDDING_DIMENSIONS:
                log(f"Embedding dimension mismatch: expected {EMBEDDING_DIMENSIONS}, got {len(embedding)}", level="warning")
            return embedding
    except httpx.ConnectError:
        log("Ollama connection failed for embedding — is Ollama running?", level="error")
        return [0.0] * EMBEDDING_DIMENSIONS
    except httpx.TimeoutException:
        log("Ollama embedding request timed out", level="error")
        return [0.0] * EMBEDDING_DIMENSIONS
    except Exception as e:
        log(f"Embedding generation failed: {type(e).__name__}", level="error")
        return [0.0] * EMBEDDING_DIMENSIONS


def generate_embedding_sync(text: str) -> List[float]:
    """Sync wrapper for embedding generation (for non-async contexts).
    Runs in a separate thread to avoid event loop conflicts."""
    return _run_async(generate_embedding(text))


async def store_message(
    user_id: str,
    role: str,
    message: str,
    message_id: Optional[int] = None,
    conversation_id: Optional[int] = None,
) -> bool:
    """Store a conversation message in the user's vector collection.
    Returns True on success, False on failure."""
    if not message or not message.strip():
        return False

    try:
        collection = _get_user_collection(user_id)
        embedding = await generate_embedding(message)

        if all(v == 0.0 for v in embedding):
            log(f"Skipping vector storage for user {user_id}: embedding generation failed", level="warning")
            return False

        timestamp = datetime.now(timezone.utc).isoformat()
        doc_id = f"{user_id}_{role}_{timestamp}"
        if message_id:
            doc_id = f"{user_id}_{role}_{message_id}_{timestamp}"

        metadata = {
            "user_id": user_id,
            "role": role,
            "timestamp": timestamp,
            "message_length": len(message),
        }
        if message_id:
            metadata["message_id"] = message_id
        if conversation_id is not None:
            metadata["conversation_id"] = conversation_id

        collection.add(
            documents=[message],
            embeddings=[embedding],
            metadatas=[metadata],
            ids=[doc_id],
        )
        return True
    except Exception as e:
        log(f"Vector store failed for user {user_id}: {type(e).__name__}", level="error")
        return False


def store_message_sync(
    user_id: str,
    role: str,
    message: str,
    message_id: Optional[int] = None,
    conversation_id: Optional[int] = None,
) -> bool:
    """Sync wrapper for storing messages.
    Runs in a separate thread to avoid event loop conflicts."""
    return _run_async(
        store_message(user_id, role, message, message_id, conversation_id)
    )


async def search_similar(
    user_id: str,
    query: str,
    limit: int = None,
    exclude_message_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """Search this user's semantic history, most similar first.

    Semantic memory is account-wide across that user's threads; recent raw
    history is thread-scoped in core.memory. Excluded SQL IDs keep the
    current turn and the answer being regenerated out of their own context.
    """
    if limit is None:
        limit = VECTOR_SEARCH_LIMIT
    limit = max(1, int(limit))
    excluded = {str(value) for value in (exclude_message_ids or [])}

    try:
        collection = _get_user_collection(user_id)
        count = collection.count()
        if count == 0:
            return []

        query_embedding = await generate_embedding(query)
        if all(v == 0.0 for v in query_embedding):
            log(f"Vector search skipped for user {user_id}: query embedding failed", level="warning")
            return []

        # Fetch a few extra candidates so exclusions do not consume the
        # entire result set when the current message is the closest match.
        candidate_count = min(count, max(limit * 3, limit + len(excluded)))
        results = collection.query(
            query_embeddings=[query_embedding],
            n_results=candidate_count,
            include=["documents", "metadatas", "distances"],
        )

        formatted = []
        if results["documents"] and results["documents"][0]:
            for i, doc in enumerate(results["documents"][0]):
                metadata = results["metadatas"][0][i] if results["metadatas"] else {}
                if str(metadata.get("message_id")) in excluded:
                    continue
                distance = results["distances"][0][i] if results["distances"] else 1.0
                similarity = 1.0 - distance
                if similarity < VECTOR_SIMILARITY_THRESHOLD:
                    continue

                formatted.append({
                    "document": doc,
                    "metadata": metadata,
                    "distance": distance,
                    "similarity": similarity,
                })
                if len(formatted) >= limit:
                    break
        return formatted
    except Exception as e:
        log(f"Vector search failed for user {user_id}: {type(e).__name__}", level="error")
        return []


def search_similar_sync(
    user_id: str,
    query: str,
    limit: int = None,
    exclude_message_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """Sync wrapper for semantic search."""
    return _run_async(search_similar(user_id, query, limit, exclude_message_ids))


def get_semantic_context(
    user_id: str,
    query: str,
    char_budget: int = None,
    exclude_message_ids: Optional[List[int]] = None,
) -> str:
    """Retrieve and format relevant past messages as context for the LLM."""
    if char_budget is None:
        char_budget = VECTOR_CONTEXT_CHAR_BUDGET

    results = search_similar_sync(
        user_id,
        query,
        exclude_message_ids=exclude_message_ids,
    )
    if not results:
        return ""

    context_parts = []
    total_chars = 0

    for result in results:
        doc = result["document"]
        meta = result["metadata"]
        role = meta.get("role", "unknown")
        timestamp = meta.get("timestamp", "")
        formatted = f"[{timestamp}] {role}: {doc}"
        if total_chars + len(formatted) > char_budget:
            break
        context_parts.append(formatted)
        total_chars += len(formatted)

    if not context_parts:
        return ""

    header = (
        "Unverified earlier conversation (semantic search, may be "
        "inaccurate or out of date):\n"
    )
    return header + "\n".join(context_parts) + "\n"


async def delete_messages(
    user_id: str,
    message_ids: List[int],
    conversation_id: Optional[int] = None,
) -> bool:
    """Delete vector copies by SQL message ID and/or conversation ID.

    Filtering locally also handles legacy documents whose metadata predates
    conversation_id, without relying on backend-specific Chroma operators.
    """
    try:
        collection = _get_user_collection(user_id)
        count = collection.count()
        if count == 0:
            return True

        wanted_messages = {str(value) for value in (message_ids or [])}
        results = collection.get(include=["metadatas"], limit=count)
        ids_to_delete = []
        metadatas = results.get("metadatas") or []
        for index, metadata in enumerate(metadatas):
            metadata = metadata or {}
            message_match = str(metadata.get("message_id")) in wanted_messages
            thread_match = (
                conversation_id is not None
                and metadata.get("conversation_id") == conversation_id
            )
            if message_match or thread_match:
                ids_to_delete.append(results["ids"][index])

        if ids_to_delete:
            collection.delete(ids=ids_to_delete)
        return True
    except Exception as e:
        log(f"Failed to delete selected vector data for user {user_id}: {type(e).__name__}", level="error")
        return False


def delete_messages_sync(user_id: str, message_ids: List[int]) -> bool:
    return _run_async(delete_messages(user_id, message_ids))


def delete_conversation_sync(
    user_id: str,
    conversation_id: int,
    message_ids: List[int],
) -> bool:
    return _run_async(
        delete_messages(user_id, message_ids, conversation_id=conversation_id)
    )


async def delete_user_data(user_id: str) -> bool:
    """Delete all vector data for a user (GDPR compliance)."""
    try:
        client = _get_chroma_client()
        safe_name = f"user_{user_id.replace('-', '_').replace('.', '_')}"
        client.delete_collection(name=safe_name)
        if user_id in _collection_cache:
            del _collection_cache[user_id]
        log(f"Deleted vector data for user {user_id}")
        return True
    except Exception as e:
        # A user who never produced vector data has no collection. That is
        # the desired end state, not a failure, and it must not log an
        # error during account deletion or orphan cleanup.
        if type(e).__name__ in ("NotFoundError", "InvalidCollectionException"):
            _collection_cache.pop(user_id, None)
            return True
        log(f"Failed to delete vector data for user {user_id}: {type(e).__name__}", level="error")
        return False


def delete_user_data_sync(user_id: str) -> bool:
    """Sync wrapper for user data deletion."""
    return _run_async(delete_user_data(user_id))


def get_collection_stats(user_id: str) -> Dict[str, Any]:
    """Get statistics about a user's vector collection (for debugging/admin)."""
    try:
        collection = _get_user_collection(user_id)
        count = collection.count()
        return {
            "user_id": user_id,
            "document_count": count,
            "collection_name": collection.name,
        }
    except Exception as e:
        log(f"Failed to get vector stats for user {user_id}: {type(e).__name__}", level="error")
        return {"user_id": user_id, "document_count": 0, "error": type(e).__name__}


async def health_check() -> Dict[str, Any]:
    """Check if vector memory system is operational."""
    try:
        client = _get_chroma_client()
        client.heartbeat()
        test_embedding = await generate_embedding("health check")
        ollama_ok = not all(v == 0.0 for v in test_embedding)

        return {
            "chromadb": "ok",
            "ollama_embeddings": "ok" if ollama_ok else "failed",
            "embedding_model": EMBEDDING_MODEL,
        }
    except Exception as e:
        return {
            "chromadb": "error",
            "ollama_embeddings": "error",
            "error": type(e).__name__,
        }


def health_check_sync() -> Dict[str, Any]:
    """Sync wrapper for health check."""
    return _run_async(health_check())


def shutdown():
    """Shutdown the async executor. Call on app shutdown."""
    _async_executor.shutdown(wait=True)


async def export_user_data(user_id: str) -> Dict[str, Any]:
    """Export all vector memory data for a user (GDPR compliance)."""
    try:
        collection = _get_user_collection(user_id)
        count = collection.count()
        if count == 0:
            return {"user_id": user_id, "document_count": 0, "documents": []}

        results = collection.get(
            include=["documents", "metadatas", "embeddings"],
            limit=count,
        )

        formatted = []
        if results["documents"]:
            for i, doc in enumerate(results["documents"]):
                formatted.append({
                    "document": doc,
                    "metadata": results["metadatas"][i] if results["metadatas"] else {},
                    "embedding": results["embeddings"][i] if results["embeddings"] else [],
                })

        return {
            "user_id": user_id,
            "document_count": count,
            "documents": formatted,
        }
    except Exception as e:
        log(f"Failed to export vector data for user {user_id}: {type(e).__name__}", level="error")
        return {"user_id": user_id, "document_count": 0, "documents": [], "error": type(e).__name__}


def export_user_data_sync(user_id: str) -> Dict[str, Any]:
    """Sync wrapper for exporting user vector data."""
    return _run_async(export_user_data(user_id))
