# 🧠 Tests for history trimming — a safeguard against silently exceeding
# the model's real context window on a long conversation.

from backend.core.ai_engine import _trim_history


def test_short_history_is_unchanged():
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello!"},
    ]
    assert _trim_history(history) == history


def test_long_history_gets_trimmed_to_budget():
    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 1000}
        for i in range(20)
    ]
    trimmed = _trim_history(long_history)
    total_chars = sum(len(m["content"]) for m in trimmed)
    assert total_chars <= 6000


def test_most_recent_message_always_survives():
    long_history = [
        {"role": "user", "content": f"message {i} " + "x" * 990} for i in range(20)
    ]
    trimmed = _trim_history(long_history)
    assert trimmed[-1] == long_history[-1]


def test_order_is_preserved_oldest_to_newest():
    history = [{"role": "user", "content": f"msg{i}"} for i in range(10)]
    trimmed = _trim_history(history)
    contents = [m["content"] for m in trimmed]
    assert contents == sorted(contents, key=lambda c: int(c.replace("msg", "")))


def test_single_huge_message_still_included_alone():
    huge_history = [{"role": "user", "content": "y" * 50000}]
    trimmed = _trim_history(huge_history)
    assert len(trimmed) == 1
    assert trimmed[0] == huge_history[0]


def test_empty_history_returns_empty():
    assert _trim_history([]) == []


def test_ai_engine_applies_trimming_via_build_messages():
    from backend.core.ai_engine import AIEngine
    ai = AIEngine()
    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 1000}
        for i in range(20)
    ]
    messages = ai._build_messages("new question", {"history": long_history})
    # System context (base prompt, clock) is not conversation history, so
    # the budget check counts only the user/assistant turns.
    history_in_messages = [
        m for m in messages[:-1] if m.get("role") in ("user", "assistant")
    ]
    total_chars = sum(len(m["content"]) for m in history_in_messages)
    assert total_chars <= 6000
    # The new message itself must still be last and untouched.
    assert messages[-1] == {"role": "user", "content": "new question"}