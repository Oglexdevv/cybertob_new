# 🧠 Tool: Search Vector Memory
# Search the user's long-term semantic memory for relevant past conversations

from backend.core.vector_memory import search_similar_sync


def search_vector_memory_tool(query: str, user_id: str, limit: int = 5) -> str:
    """
    Search the user's long-term conversation memory for semantically similar content.
    Returns formatted results or a message if nothing relevant found.
    """
    results = search_similar_sync(user_id, query, limit)

    if not results:
        return "[chat] No relevant past conversations found for that query."

    # Format results for the AI
    formatted = []
    for i, result in enumerate(results, 1):
        doc = result["document"]
        meta = result["metadata"]
        role = meta.get("role", "unknown")
        timestamp = meta.get("timestamp", "")
        similarity = result.get("similarity", 0.0)

        formatted.append(
            f"{i}. [{timestamp}] {role} (similarity: {similarity:.2f}): {doc}"
        )

    return f"[chat] Found {len(results)} relevant past conversation(s):\n" + "\n".join(formatted)


def search_vector_memory_tool_sync(query: str, user_id: str, limit: int = 5) -> str:
    """Sync wrapper."""
    return search_vector_memory_tool(query, user_id, limit)