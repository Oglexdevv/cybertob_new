# 🧠 Tool: Remember Fact
# Store a fact the user explicitly tells us to remember

from backend.core.memory import remember
from backend.core.memory_rules import extract_memory_fact


def remember_fact_tool(key: str, value: str, user_id: str) -> str:
    """
    Store a fact about the user.
    Returns confirmation message with [chat] prefix for source tracking.
    """
    remember(user_id, key, value)
    return f"[chat] Got it. I will remember your {key}."


def remember_fact_tool_sync(key: str, value: str, user_id: str) -> str:
    """Sync wrapper."""
    return remember_fact_tool(key, value, user_id)


# Also provide a tool that extracts facts from natural language
def extract_and_remember_tool(message: str, user_id: str) -> str:
    """
    Extract a memory fact from a natural language message and store it.
    Returns the confirmation message or None if no fact found.
    """
    fact = extract_memory_fact(message)
    if fact:
        key, value = fact
        remember(user_id, key, value)
        return f"[chat] Got it. I will remember your {key}."
    return None


def extract_and_remember_tool_sync(message: str, user_id: str) -> str:
    """Sync wrapper."""
    return extract_and_remember_tool(message, user_id)