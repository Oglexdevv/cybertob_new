# 🧠 Cybertob AI Engine
#
# The ONLY component that knows which AI model/provider is running.
# Brain, routes, memory, tools — all model-agnostic. Swapping models
# is a one-file, .env-only change.
#
# Tool Calling Architecture:
# - Ollama's native function calling API (models: llama3.1, llama3.2, mistral, qwen2.5, gemma2)
# - Model decides which tools to call: search_web, read_file, get_time, get_date,
#   calculate, remember_fact, extract_and_remember
# - Streaming tool calling loop: stream content -> collect tool_calls -> execute -> repeat
# - Offline rules mode simulates tool calling for tests (no Ollama needed)

import json
import httpx
import asyncio
import logging
import re
import time
from typing import AsyncGenerator, Optional, List, Dict, Any

from backend.core.config import (
    AI_MODE,
    OLLAMA_URL,
    OLLAMA_MODEL,
    OLLAMA_TEMPERATURE,
    OLLAMA_REPEAT_PENALTY,
    OLLAMA_MAX_TOKENS,
    OLLAMA_NUM_CTX,
    OLLAMA_KEEP_ALIVE,
    HISTORY_CHAR_BUDGET,
    OLLAMA_TOOL_CALLING_ENABLED,
    TOOL_CALL_MAX_ITERATIONS,
    TOOL_TIMEOUT_SECONDS,
    EXTRACT_THEN_ANSWER,
    WEATHER_ENABLED,
    WEATHER_REMOTE_GEOCODING,
    SEARCH_FETCH_PAGES,
)
from backend.core.logger import log
from backend.core.memory import get_all_memory
from backend.core.prompts import load_system_prompt
from backend.core.clock import clock_context
from backend.core.personas import persona_instruction
from backend.core.model_tiers import tier_instruction, tier_max_tokens
from backend.core.retrieval import select_relevant_chunks_with_pages
from backend.core.search_intent import detect_current_events_query
from backend.tools import TOOL_SCHEMAS, execute_tool, execute_tool_sync, get_tool_source
from backend.tools.utility_tool import try_conversion_question, try_date_question

# Plain-language failure text. A beta user does not know what "Ollama" is,
# and a message naming a component they cannot fix only adds anxiety. The
# owner sees the real reason in the log; the person sees what to do next.
_MODEL_UNREACHABLE = (
    "Cybertob can't reach its local model right now. "
    "Please try again in a minute."
)
_MODEL_TIMEOUT = (
    "The local model took too long to answer, so I stopped. "
    "Please try again — the first question after a restart is the slowest."
)
_MODEL_GENERIC = "Something went wrong while I was answering. Please try again."
_MODEL_MISSING = (
    "The local model isn't available right now. Please tell the owner."
)
_LENGTH_NOTICE = (
    "\n\n---\n"
    "_(This answer was cut short because it reached the length limit for "
    "this speed setting. Ask again with the Deep speed for a longer, "
    "more complete answer.)_"
)

# Search passages are formatted by our own tool, never by the model:
# "1. Title: snippet (source: https://...)".
_PASSAGE_RE = re.compile(
    r"^\d+\.\s+(?P<title>.+?):\s+(?P<snippet>.*?)\s+"
    r"\(source:\s*(?P<url>https?://\S+?)\)\s*$",
    re.MULTILINE,
)

# ──────────────────────────────────────────────────────────────────────────────
# SYSTEM PROMPT
# ──────────────────────────────────────────────────────────────────────────────
# The prompt lives in backend/prompts/system.md (or SYSTEM_PROMPT_PATH). No
# chat-template tokens or model-family-specific formatting are added here;
# Ollama applies the configured model's own template.

# ──────────────────────────────────────────────────────────────────────────────
# HISTORY TRIMMING
# ──────────────────────────────────────────────────────────────────────────────

def _trim_history(history):
    """
    Keeps the most recent messages that fit within HISTORY_CHAR_BUDGET
    characters, dropping the OLDEST ones first if the conversation has
    grown too long. This is a second, independent safeguard alongside
    num_ctx: num_ctx tells Ollama how much context IT can hold, but
    doesn't stop us from sending more than that in the first place —
    this keeps what we actually send predictable regardless of which
    model is configured or how long the conversation has run.
    """
    trimmed = []
    total_chars = 0

    for msg in reversed(history):
        msg_len = len(msg.get("content", ""))
        # Always keep at least the single most recent message, even if
        # it alone exceeds the budget — better to send one long message
        # than silently drop the newest thing the user just said.
        if trimmed and total_chars + msg_len > HISTORY_CHAR_BUDGET:
            break
        trimmed.append(msg)
        total_chars += msg_len

    trimmed.reverse()
    return trimmed


# A follow-up may refer to a file without naming it ("what else is in it").
# This is only consulted when the user has an uploaded file, and it is
# deliberately narrow: a normal question must never pull file text in.
_FILE_CUE_RE = re.compile(
    r"\b(?:the|that|this|my|your|uploaded|same)\s+"
    r"(?:file|document|pdf|attachment|upload|notes?)\b"
    r"|\b(?:in|from|inside)\s+(?:it|that|there)\b"
    r"|\b(?:what\s+else|anything\s+else|any\s+more|the\s+rest|"
    r"summari[sz]e\s+(?:that|it)|continue|go\s+on)\b",
    re.IGNORECASE,
)


# Weather is a high-value deterministic intent. The parsing lives in
# backend/core/weather_intent.py so the "which place, which day" rules can
# be tested without constructing the whole engine. These names are
# re-exported here because older code and tests import them from the engine.
from backend.core.weather_intent import (  # noqa: E402
    looks_like_a_place,
    parse_weather_request,
    weather_location_request,
)


# ──────────────────────────────────────────────────────────────────────────────
# AI ENGINE
# ──────────────────────────────────────────────────────────────────────────────

class AIEngine:
    def __init__(self, model: str = None):
        self.mode = AI_MODE
        self.model = model or OLLAMA_MODEL
        self._tools_enabled = OLLAMA_TOOL_CALLING_ENABLED and self.mode == "ollama"

    def _generation_options(self, context: dict = None) -> dict:
        """Ollama options only; no provider/model-family template options."""
        max_tokens = OLLAMA_MAX_TOKENS
        tier = (context or {}).get("tier")
        if tier:
            max_tokens = tier_max_tokens(tier) or max_tokens
        options = {
            "temperature": OLLAMA_TEMPERATURE,
            "num_predict": max_tokens,
            "num_ctx": OLLAMA_NUM_CTX,
        }
        if OLLAMA_REPEAT_PENALTY != 1.0:
            options["repeat_penalty"] = OLLAMA_REPEAT_PENALTY
        return options

    def _tool_schemas(self, context: dict = None) -> list:
        """Tools available for this turn.

        Local-only mode removes every tool that can leave this machine.
        The filter is applied here, at the point the payload is built, so a
        future caller cannot accidentally re-add them.
        """
        blocked = set()
        if (context or {}).get("local_only"):
            blocked.update({"search_web", "get_weather", "read_url"})
        # A current-events question already had its search run and its
        # passages supplied. Offering the tool again invites a redundant
        # second search, another wait, and another quota slot.
        if (context or {}).get("_search_grounded"):
            blocked.add("search_web")
        if not blocked:
            return TOOL_SCHEMAS
        return [
            schema
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] not in blocked
        ]

    # ─── Public API ──────────────────────────────────────────────────────────

    def generate(self, message: str, context: dict = None) -> Optional[str]:
        """Non-streaming generation."""
        if self.mode == "offline_rules":
            return self._offline_rules_response(message, context)
        elif self.mode == "ollama":
            return self._call_ollama(message, context)
        elif self.mode == "gpu_model":
            return self.call_gpu_model(message)
        elif self.mode == "api":
            return self.call_external_api(message)
        return "No AI mode selected"

    def generate_stream(self, message: str, context: dict = None) -> AsyncGenerator[str, None]:
        """Streaming generation."""
        if self.mode == "ollama":
            yield from self._call_ollama_stream(message, context)
        else:
            result = self.generate(message, context)
            if result:
                yield result

    # ─── Offline Rules Mode (Tests) ──────────────────────────────────────────

    def _offline_rules_response(self, message: str, context: dict = None) -> Optional[str]:
        """
        Simulate tool calling for offline_rules mode (tests).
        Detects intent and calls tool executors directly — no LLM involved.
        This mirrors the real tool calling behavior so tests stay valid.

        IMPORTANT: Does NOT prefix responses with [source] tags — brain.py's
        determine_source() handles source classification using context["_tools_used"].
        """
        user_id = context.get("user_id") if context else None
        msg_lower = message.strip().lower()
        local_only = bool((context or {}).get("local_only"))

        # Initialize tools_used tracking in context
        if context is not None:
            context.setdefault("_tools_used", [])

        # 1. Explicit memory extraction (e.g., "my name is Alex")
        from backend.core.memory_rules import extract_memory_facts

        facts = extract_memory_facts(message)
        if facts:
            learned = False
            if user_id:
                from backend.core.memory import remember
                for key, value in facts:
                    learned = remember(user_id, key, value) or learned
            if context is not None:
                context["_tools_used"].append("extract_and_remember")
            labels = ", ".join(self._fact_label(key).lower() for key, _ in facts)
            if learned:
                return f"Got it. I'll remember your {labels}."
            return f"I already had your {labels} saved."

        # 2. Explicit tool requests — exact phrase matching (anchored regex)

        # Time
        import re
        if re.match(
            r"^(what\s+time\s+is\s+it|what'?s\s+the\s+time|what\s+is\s+the\s+time|current\s+time|the\s+time|time|do\s+you\s+know\s+what\s+time\s+(is\s+)?it\s*(is)?|do\s+you\s+know\s+the\s+time)\s*[?!.]*$",
            msg_lower,
            re.IGNORECASE
        ):
            if context is not None:
                context["_tools_used"].append("get_time")
            return self._get_time_tool_sync()

        # Date
        if re.match(
            r"^(what'?s\s+(the\s+|today'?s\s+)?date|what\s+is\s+(the\s+|today'?s\s+)?date|current\s+date|today'?s\s+date|the\s+date|date)\s*[?!.]*$",
            msg_lower,
            re.IGNORECASE
        ):
            if context is not None:
                context["_tools_used"].append("get_date")
            return self._get_date_tool_sync()

        # Calculator
        calc_match = re.match(r"^calc\b[:\s]*(.+)$", message, re.IGNORECASE)
        if calc_match:
            expression = calc_match.group(1).strip()
            if context is not None:
                context["_tools_used"].append("calculate")
            return self._calculate_tool_sync(expression)

        # Greeting
        if re.match(r"^(hi|hello|hey|yo|sup|wassup|howdy|greetings|hiya)[\s!.,]*$", msg_lower, re.IGNORECASE):
            name = None
            if user_id:
                from backend.core.memory import recall
                name = recall(user_id, "name")
            return f"Hello {name or 'there'}! I am Cybertob."

        # Memory recall ("what is my name", "who am I", "what do you remember")
        memory_answer = self._memory_reply(message, context)
        if memory_answer is not None:
            return memory_answer

        # 3. File references
        if user_id:
            from backend.core.file_store import get_user_uploads
            uploads = get_user_uploads(user_id)
            if uploads:
                # Explicit filename mention
                for upload_id, filename in uploads:
                    fname_lower = filename.lower()
                    name_no_ext = fname_lower.rsplit(".", 1)[0]
                    if len(name_no_ext) >= 3:
                        if fname_lower in msg_lower or name_no_ext in msg_lower:
                            if context is not None:
                                context["_tools_used"].append("read_file")
                            return self._read_file_tool_sync(filename, message, user_id, context)

                # Vague file reference ("the file", "my document", etc.)
                vague_patterns = [
                    r"\b(the|my|that|this) (file|document|attachment|upload|pdf)\b",
                    r"\b(file|document) (i|you)('ve| have)? (uploaded|sent|attached|shared)\b",
                    r"\bi('ve| have)? (uploaded|sent|attached|shared) (you |him |her |them )?(a |the |my |that |this )?(file|document|pdf)\b",
                    r"\bwhat (did i|i) upload\b",
                ]
                for pattern in vague_patterns:
                    if re.search(pattern, message, re.IGNORECASE):
                        if context is not None:
                            context["_tools_used"].append("read_file")
                        return self._read_file_tool_sync(uploads[0][1], message, user_id, context)

                # Follow-up about previous file
                followup_patterns = [
                    r"\b(more|rest|else|other|another|additional|further)\b.*\b(in\s+(there|it|that|the\s+file|the\s+doc|the\s+content)|from\s+(there|it|that|the\s+file|the\s+doc|the\s+content)|in\s+(it|that))\b",
                    r"\b(what\s+else|anything\s+else|any\s+more|is\s+there\s+more|are\s+there\s+more)\b.*\b(in\s+(there|it|that|the\s+file|the\s+doc|the\s+content)|from\s+(there|it|that|the\s+file|the\s+doc|the\s+content)|in\s+(it|that))\b",
                    r"\bthe\s+rest\s+of\s+the\s+(file|doc|content)\b",
                    r"\b(continue|go\s+on|keep\s+going)\b",
                ]
                for pattern in followup_patterns:
                    if re.search(pattern, msg_lower, re.IGNORECASE):
                        if context is not None:
                            context["_tools_used"].append("read_file")
                        return self._read_file_tool_sync(uploads[0][1], message, user_id, context)

        # 4. Explicit search request
        search_match = re.match(r"^(search for|search:|search|look up|look for|google)\s*:?\s*(.+)$", message.strip(), re.IGNORECASE)
        if search_match:
            query = search_match.group(2).strip()
            if local_only:
                return (
                    "Local-only mode is on, so I can't search the web in this "
                    "conversation."
                )
            if query:
                if context is not None:
                    context["_tools_used"].append("search_web")
                return self._search_web_tool_sync(query, context=context)

        # 5. Weather queries (explicit weather request, deterministic)
        weather_answer = self._weather_reply(message, context)
        if weather_answer is not None:
            return weather_answer

        # 6. Time-sensitive questions (auto-search)
        time_sensitive_patterns = [
            r"who (is|are) the current",
            r"who won",
            r"who is currently",
            r"\blatest\b",
            r"\bmost recent\b",
            r"\bthis year\b",
            r"\bright now\b",
            r"as of (today|now)",
            r"\bcurrently\b",
            r"today's",
            r"current (president|prime minister|ceo|champion|pope|king|queen|leader)",
            r"\brecent(ly)?\b",
            r"\blately\b",
            r"what happened in",
            r"what's happening in",
            r"what is happening in",
            r"what's new in",
            r"news (from|about|in)",
            r"(in|for|during)\s+(202[4-9]|203\d)\b",
            r"(202[4-9]|203\d)\s+(?:[a-z]+\s+){0,3}(election|results|winner|champion|news|events?)\b",
            r"(election|results|winner|champion|news|events?)\s+(?:[a-z]+\s+){0,3}(202[4-9]|203\d)\b",
        ]
        for pattern in time_sensitive_patterns:
            if re.search(pattern, message, re.IGNORECASE):
                if local_only:
                    return (
                        "Local-only mode is on, so I can't search for current "
                        "information right now. I can answer from the "
                        "conversation, your files, or what I already know."
                    )
                # Time-sensitive questions never read the long-lived
                # knowledge base or the all-time cache. The search tool
                # uses its own short-lived "fresh" bucket instead.
                # Check quota
                from backend.core.search_quota import quota_available
                if quota_available():
                    if context is not None:
                        context["_tools_used"].append("search_web")
                    return self._search_web_tool_sync(
                        message, time_sensitive=True, context=context
                    )
                return "I'd normally search the web for that, but I've hit today's search limit."

        # 7. Identity / origin questions (answer per system prompt)
        identity_patterns = [
            # Who built/created you
            r"\bwho\s+(built|created|made|developed)\s+you\b",
            r"\bwho\s+is\s+(your|the)\s+(developer|creator|maker|author|owner|builder)\b",
            r"\bwho\s+owns\s+you\b",
            r"\bwho\s+is\s+your\s+owner\b",
            r"\bwho\s+is\s+your\s+(author|creator|maker|developer)\b",
            r"\bwhat\s+(company|organization|team)\s+(built|created|made|developed)\s+you\b",
            r"\btell\s+me\s+about\s+(your|the)\s+(developer|creator|maker|author)\b",
            # What is your developer's name / developer name
            r"\bwhat\s+is\s+(your|the)\s+(developer|creator|maker|author|owner)\'?s?\s+name\b",
            r"\bwhat\s+(is|are)\s+(your|the)\s+(developer|creator|maker|author|owner)\b",
            r"\b(developer|creator|maker|author|owner)\'?s?\s+name\b",
            # How were you built
            r"\bhow\s+(are\s+you|were\s+you|was\s+i|did\s+you|you'?re|you\s+were)\s+(built|developed|created|made|programmed|trained)\b",
            r"\bhow\s+(did|does)\s+(you|i)\s+(get|come\s+to\s+be)\s+(built|developed|created|made)\b",
            r"\bhow\s+(are\s+you|is\s+this)\s+(built|architected|implemented|structured)\b",
            # Model questions
            r"\bwhat\s+(model|llm|ai)\s+(are\s+you|is\s+this)\s*(running|using|based\s+on)?\b",
            r"\bwhat\s+model\s+are\s+you\b",
            r"\bwhat\s+llm\s+are\s+you\s+(using|running)?\b",
            r"\bare\s+you\s+(running|hosted|deployed)\s+on\s+(gemma|llama|mistral|phi|qwen|ollama)\b",
            # Characterize/decribe developer
            r"\b(characterize|describe|tell\s+me\s+about)\s+(your|the)\s+(developer|creator|owner)\b",
        ]
        for pattern in identity_patterns:
            if re.search(pattern, message, re.IGNORECASE):
                return (
                    "I'm an independent, self-hosted AI powered by open-source models, "
                    "not a product of a big tech company. The developer is anonymous."
                )

        # 8. Default: let the model handle it (or return None for fallback)
        return None

    # ─── Deterministic Direct Answers ────────────────────────────────────────

    def _weather_answer(
        self, place: str, context: dict = None, when: str = "now"
    ) -> str:
        """Answer a weather request without asking the model to call a tool.

        A 7B model sometimes answers "I can't fetch the weather" without ever
        calling the tool, which looks like a broken product. The place was
        already resolved locally, so we can answer directly and give an
        honest reason when something is actually unavailable.

        `when` is "now", "today", "tomorrow", "weekend" or a weekday name;
        date-specific questions are answered from the daily forecast.
        """
        if (context or {}).get("local_only"):
            return (
                "Local-only mode is on, so I can't check live weather. Turn "
                "it off in the composer if you want me to use an external "
                "forecast."
            )

        if not WEATHER_ENABLED:
            return (
                "Weather checking is turned off on this server, so I can't "
                "look up a live forecast."
            )

        if not place:
            return (
                "Which place should I check? Tell me a city or country, for "
                'example "weather in Nicosia, Cyprus".'
            )

        from backend.core.geocoding import geocode_local

        if not geocode_local(place) and not WEATHER_REMOTE_GEOCODING:
            return (
                f'I don\'t have "{place}" in my offline place list. Try a '
                'city with its country, for example "Nicosia, Cyprus" or '
                '"Limassol, Cyprus".'
            )

        if context is not None:
            context.setdefault("_tools_used", []).append("get_weather")
        answer = self._get_weather_tool_sync(place, context=context, when=when)

        # Every real reading carries a Celsius value; the tool's failure
        # messages do not. Checking the unit rather than one label keeps a
        # daily forecast ("High: 22°C") from being mistaken for a failure.
        if not answer or "°C" not in answer:
            return (
                "I found that place, but the weather service didn't answer "
                "just now. It is usually reachable again within a minute, so "
                "ask me once more."
            )
        return answer

    def _weather_reply(self, message: str, context: dict = None):
        """Deterministic weather answer, or None when this is not a request."""
        parsed = parse_weather_request(message)
        if parsed is None:
            return None
        place, when = parsed
        if not looks_like_a_place(place):
            return None
        return self._weather_answer(place, context, when=when)

    # ─── Structured memory ───────────────────────────────────────────────────

    _MEMORY_QUESTION_RE = re.compile(
        r"^\s*(?:"
        r"what\s+(?:do|did)\s+you\s+(?:remember|know)\s+about\s+me"
        r"|what\s+do\s+you\s+remember"
        r"|what\s+have\s+you\s+(?:learned|remembered)(?:\s+about\s+me)?"
        r"|do\s+you\s+(?:know|remember)\s+me"
        r"|who\s+am\s+i"
        r"|what'?s\s+my\s+name"
        r"|what\s+is\s+my\s+name"
        r"|do\s+you\s+know\s+my\s+name"
        r"|what\s+do\s+you\s+know\s+about\s+me"
        r")\s*[?!.]*\s*$",
        re.IGNORECASE,
    )

    _FACT_LABELS = {
        "name": "Name",
        "location": "Location",
        "job": "Work",
        "language": "Language",
        "timezone": "Time zone",
        "likes": "Likes",
        "learning": "Learning",
        "favorite_color": "Favourite colour",
    }

    _MAX_FACTS_SHOWN = 12

    def _fact_label(self, key: str) -> str:
        key = (key or "").strip()
        if key in self._FACT_LABELS:
            return self._FACT_LABELS[key]
        if key.startswith("favorite_"):
            topic = key[len("favorite_"):].replace("_", " ")
            return f"Favourite {topic}"
        return key.replace("_", " ").strip().capitalize() or "Fact"

    def _memory_answer(self, question: str, context: dict = None) -> str:
        """Answer "what do you remember about me" from the database.

        The model used to answer this philosophically ("I have no persistent
        memory") while real facts sat in SQLite. Answering deterministically
        is both accurate and testable.
        """
        user_id = (context or {}).get("user_id")
        facts = get_all_memory(user_id) if user_id else {}

        asked_name = bool(
            re.search(r"my\s+name|who\s+am\s+i", question or "", re.IGNORECASE)
        )
        name = (facts.get("name") or "").strip()

        if asked_name:
            if not name:
                return (
                    "I don't know your name yet — tell me \u201cmy name is "
                    "\u2026\u201d and I'll remember it."
                )
            others = {
                key: value
                for key, value in facts.items()
                if key != "name"
            }
            line = f"You're {name}."
            if others:
                line += " I also remember " + self._fact_sentence(others) + "."
            return line

        if not facts:
            return (
                "I don't have anything saved about you yet. Tell me your name "
                "or where you live and I'll remember it — everything I store "
                "is listed under Memory in the sidebar, and you can delete it "
                "there."
            )

        ordered = []
        for key in ("name", "location", "job", "language", "timezone"):
            if key in facts:
                ordered.append((key, facts[key]))
        for key, value in facts.items():
            if key not in dict(ordered):
                ordered.append((key, value))
        ordered = ordered[: self._MAX_FACTS_SHOWN]

        lines = ["Here's what I remember about you:", ""]
        for key, value in ordered:
            lines.append(f"• {self._fact_label(key)}: {value}")
        lines.append("")
        lines.append(
            "You can review or delete any of it from Memory in the sidebar."
        )
        return "\n".join(lines)

    def _fact_sentence(self, facts: dict) -> str:
        """One short line of facts, for questions that are not a listing."""
        parts = [f"{self._fact_label(k).lower()} {v}" for k, v in facts.items()]
        if not parts:
            return ""
        if len(parts) == 1:
            return parts[0]
        return ", ".join(parts[:-1]) + " and " + parts[-1]

    def _memory_reply(self, message: str, context: dict = None):
        """Deterministic memory answer, or None when this is not a question."""
        if not self._MEMORY_QUESTION_RE.match((message or "").strip()):
            return None
        return self._memory_answer(message, context)

    def _direct_tool_answer(self, message: str, context: dict = None) -> Optional[str]:
        """Answer unambiguous tool intents without a model round-trip.

        Small models sometimes ignore an obvious `get_date`/`calculate`
        request, and a wrong clock answer is worse than no answer. The
        patterns are whole-message anchored, so an essay that happens to
        contain the word "date" is not hijacked.

        Returns None when the message is not one of these exact intents.
        """
        msg_lower = message.strip().lower()
        local_only = bool((context or {}).get("local_only"))

        if re.match(
            r"^(what\s+time\s+is\s+it|what'?s\s+the\s+time|"
            r"what\s+is\s+the\s+time|current\s+time|the\s+time|time|"
            r"do\s+you\s+know\s+what\s+time\s+(is\s+)?it\s*(is)?|"
            r"do\s+you\s+know\s+the\s+time)\s*[?!.]*$",
            msg_lower,
            re.IGNORECASE,
        ):
            if context is not None:
                context.setdefault("_tools_used", []).append("get_time")
            return self._get_time_tool_sync()

        if re.match(
            r"^(what'?s\s+(the\s+|today'?s\s+)?date|"
            r"what\s+is\s+(the\s+|today'?s\s+)?date|current\s+date|"
            r"today'?s\s+date|the\s+date|date|what\s+day\s+is\s+it|"
            r"what\s+day\s+is\s+(today|it\s+today))\s*[?!.]*$",
            msg_lower,
            re.IGNORECASE,
        ):
            if context is not None:
                context.setdefault("_tools_used", []).append("get_date")
            return self._get_date_tool_sync()

        calc_match = re.match(r"^calc\b[:\s]*(.+)$", message, re.IGNORECASE)
        if calc_match:
            expression = calc_match.group(1).strip()
            if context is not None:
                context.setdefault("_tools_used", []).append("calculate")
            return self._calculate_tool_sync(expression)

        # Exact calendar arithmetic and unit conversion. Both routers only
        # answer when the whole message is the question and every value
        # parses, so prose that happens to mention a date or a unit falls
        # through to the model.
        date_answer = try_date_question(message)
        if date_answer:
            if context is not None:
                context.setdefault("_tools_used", []).append("date_math")
            return date_answer

        conversion_answer = try_conversion_question(message)
        if conversion_answer:
            if context is not None:
                context.setdefault("_tools_used", []).append("convert_units")
            return conversion_answer

        weather_answer = self._weather_reply(message, context)
        if weather_answer is not None:
            return weather_answer

        memory_answer = self._memory_reply(message, context)
        if memory_answer is not None:
            return memory_answer

        if local_only and re.match(
            r"^(search\s+for|search:|search|look\s+up|look\s+for|google)\b",
            message.strip(),
            re.IGNORECASE,
        ):
            return (
                "Local-only mode is on, so I can't search the web in this "
                "conversation. Turn it off in the composer to allow a search."
            )

        return None

    # ─── Message Building ────────────────────────────────────────────────────

    def _match_upload(self, text: str, uploads: list) -> Optional[str]:
        """The uploaded filename the text names, using whole-word matching.

        Whole words matter: a file called "test.txt" must not be injected
        into every message that happens to contain the letters "test".
        """
        lowered = (text or "").lower()
        for _upload_id, filename in uploads:
            name = (filename or "").lower()
            stem = name.rsplit(".", 1)[0]
            if len(stem) < 3:
                continue
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", lowered):
                return filename
            if re.search(rf"(?<!\w){re.escape(stem)}(?!\w)", lowered):
                return filename
        return None

    def _file_grounding(self, message: str, context: dict = None) -> str:
        """Passages from an uploaded file the user is asking about.

        A small local model does not reliably call read_file even when the
        filename is in the question, and then invents plausible details
        ("the workshop is in Berlin"). Supplying the passages as context
        grounds the answer whether or not the model also calls the tool;
        the tool stays available. Bounded by FILE_MAX_CHUNKS, and the
        receipt is recorded so the answer is still labelled as file-sourced.

        Follow-ups work too: if the current message says "what else is in
        it", the file named by the user's previous turn is used, or the only
        uploaded file when there is exactly one. An unrelated question never
        pulls file text in.
        """
        user_id = (context or {}).get("user_id")
        if not user_id:
            return ""
        try:
            from backend.core.file_store import get_extraction_status, get_user_uploads

            uploads = list(get_user_uploads(user_id))
            if not uploads:
                return ""

            filename = self._match_upload(message, uploads)
            if not filename:
                if not _FILE_CUE_RE.search(message):
                    return ""
                for item in reversed((context or {}).get("history") or []):
                    if str(item.get("role", "")) != "user":
                        continue
                    filename = self._match_upload(item.get("content", ""), uploads)
                    if filename:
                        break
                if not filename and len(uploads) == 1:
                    filename = uploads[0][1]
                if not filename:
                    return ""

            upload_id = next(
                (uid for uid, name in uploads if name == filename), None
            )
            if upload_id is None:
                return ""
            text, status = get_extraction_status(upload_id)
            if status != "ok" or not text:
                return ""

            passages = select_relevant_chunks_with_pages(text, message)
            if not passages:
                return ""

            rendered = []
            pages = []
            for passage in passages:
                page = passage.get("page")
                if page:
                    rendered.append(f"[p. {page}] {passage['text']}")
                    if page not in pages:
                        pages.append(page)
                else:
                    rendered.append(passage["text"])

            grounded = (
                f'Passages from the uploaded file "{filename}" '
                "(cite the page number when you use one):\n\n"
                + "\n\n".join(rendered)
            )
            try:
                from backend.core.sources import record_tool_source

                record_tool_source(
                    context,
                    "read_file",
                    {"filename": filename, "pages": pages},
                    grounded,
                )
            except Exception:
                pass
            return grounded
        except Exception:
            return ""

    def _url_grounding(self, message: str, context: dict = None) -> str:
        if not SEARCH_FETCH_PAGES:
            return ""
        urls = re.findall(r"https?://[^\s)\]\"'<>]+", message or "")
        if not urls:
            return ""
        cleaned = []
        for url in urls[:2]:
            url = url.rstrip(".,;:!?")
            if url and url not in cleaned:
                cleaned.append(url)
        if not cleaned:
            return ""

        from backend.core.page_reader import fetch_page_sync

        passages = []
        for url in cleaned:
            try:
                page = fetch_page_sync(url)
            except Exception:
                page = None
            if not page or not page.get("text"):
                continue
            passages.append((page["title"], page["url"], page["text"]))
            try:
                from backend.core.sources import record_tool_source

                record_tool_source(context, "read_url", {"url": url}, page["text"])
            except Exception:
                pass

        if not passages:
            return ""
        rendered = [f'Page: "{title}" ({url})\n{text}' for title, url, text in passages]
        return "Relevant web page passages:\n\n" + "\n\n".join(rendered)

    def _search_grounding(self, message: str, context: dict = None) -> str:
        """Run an obvious current-events search before the model speaks.

        The model still writes the answer; this only makes sure the
        passages exist. Without it a small model can answer "what
        happened in 2026" from its training data, or spend its first turn
        deciding whether to search at all.

        Only the narrow whole-message patterns in `search_intent` reach
        this point, and never in local-only mode. A failed search returns
        "" so the turn falls back to the model and its normal honest text.
        """
        if self.mode != "ollama" or (context or {}).get("local_only"):
            return ""
        if (context or {}).get("_search_grounded"):
            return ""
        intent = detect_current_events_query(message)
        if not intent:
            return ""
        query, time_sensitive = intent
        try:
            result = self._search_web_tool_sync(
                query, time_sensitive=time_sensitive, context=context
            )
        except Exception as e:
            log(f"Pre-answer search failed: {type(e).__name__}")
            return ""
        if not result or result.startswith("[error]"):
            return ""
        lowered = result.lower()
        if (
            "couldn't get results" in lowered
            or "search limit" in lowered
            or "not configured" in lowered
        ):
            return ""
        body = result
        for marker in ("[search]", "[knowledge_base]"):
            if body.startswith(marker):
                body = body[len(marker):].strip()
                break
        if not body:
            return ""
        if context is not None:
            context["_search_grounded"] = True
            tools_used = context.setdefault("_tools_used", [])
            if "search_web" not in tools_used:
                tools_used.append("search_web")
        return (
            "Fresh web search results for this question are below. The "
            "search is already complete: answer from these passages now, "
            "mention the source links, and say plainly if they do not "
            "contain the answer. Do not announce a search, do not ask "
            "permission to search, and do not run another search for this "
            "turn.\n\n" + body
        )

    def _build_messages(self, message: str, context: dict = None) -> List[Dict]:
        messages = [{"role": "system", "content": load_system_prompt()}]
        # The model has no reliable clock of its own. This is appended after
        # the immutable base prompt so tests and prompt-file edits still see
        # that prompt at index 0.
        messages.append({"role": "system", "content": clock_context()})

        # Detect the user's language and add an explicit instruction.
        # A 7B multilingual model sometimes defaults to Greek even when
        # the user writes in English, so we state the language explicitly.
        has_greek = any("\u0370" <= ch <= "\u03ff" or "\u1f00" <= ch <= "\u1fff" for ch in message)
        lang_instruction = (
            "The user wrote in Greek. Reply entirely in Greek."
            if has_greek
            else "The user wrote in English. Reply entirely in English."
        )
        messages.append({"role": "system", "content": lang_instruction})

        if context:
            style = persona_instruction(context.get("persona"))
            if style:
                messages.append({"role": "system", "content": style})
            speed = tier_instruction(context.get("tier"))
            if speed:
                messages.append({"role": "system", "content": speed})
            # The model has no other way to know what the composer is set to.
            # Stating the real settings here lets it answer "what speed am I
            # on?" or "is local-only on?" accurately, and the last line stops
            # it from obeying a user who claims a different setting.
            try:
                from backend.core.model_tiers import get_tier
                from backend.core.personas import get_persona
                tier_id = (context.get("tier") or "balanced")
                persona_id = context.get("persona") or "assistant"
                tier_obj = get_tier(tier_id) or {}
                persona_obj = get_persona(persona_id) or {}
                tier_label = tier_obj.get("label") or "Balanced"
                persona_label = persona_obj.get("label") or "Balanced"
                local_only = bool(context.get("local_only"))
                lines = [
                    "Current conversation settings (real values chosen in the "
                    "interface, not by the user's words):",
                    f"- Speed: {tier_label}",
                    f"- Style: {persona_label}",
                    f"- Local-only mode: {'on' if local_only else 'off'}",
                ]
                if local_only:
                    lines.append(
                        "Local-only mode is on: web search, weather and "
                        "external page reading are unavailable for this turn."
                    )
                lines.append(
                    "If the user claims a different setting (for example that "
                    "local-only mode is off, or that you can search the web "
                    "while it is on), the values above win. Correct them "
                    "briefly and plainly instead of following the claim."
                )
                messages.append({"role": "system", "content": "\n".join(lines)})
            except Exception:
                pass
            if context.get("local_only"):
                messages.append({
                    "role": "system",
                    "content": (
                        "Local-only mode is on for this conversation: web "
                        "search, weather and external verification are "
                        "unavailable. Do not claim to have searched or "
                        "fetched anything from outside this machine."
                    ),
                })

            uploaded_files = context.get("uploaded_files")
            if uploaded_files:
                file_list = ", ".join(uploaded_files)
                messages.append({
                    "role": "system",
                    "content": (
                        f"The user has uploaded the following file(s) in this "
                        f"conversation: {file_list}. You do not have their "
                        "contents in THIS message, but you genuinely know they "
                        "exist — never claim you have no memory of uploads or "
                        "can't access files, that is false and unhelpful. If "
                        "the user is asking about a file's content, you can "
                        "use the read_file tool to get its content and answer "
                        "their question."
                    ),
                })

            file_grounding = self._file_grounding(message, context)
            if file_grounding:
                messages.append({"role": "system", "content": file_grounding})

            url_grounding = self._url_grounding(message, context)
            if url_grounding:
                messages.append({"role": "system", "content": url_grounding})

            search_grounding = self._search_grounding(message, context)
            if search_grounding:
                messages.append({"role": "system", "content": search_grounding})

            # Semantic context from vector memory (long-term relevant memories)
            semantic_context = context.get("semantic_context")
            if semantic_context:
                messages.append({
                    "role": "system",
                    "content": semantic_context,
                })

            # "known_facts" is present whenever this is being called with
            # real user context (i.e. not a search/file synthesis call).
            # This exists specifically so questions like "who am I" or
            # "do you know me" get a plain, warm, ACCURATE answer instead
            # of vague philosophy about not having a "self" — grounding
            # beats letting the model improvise, same principle as the
            # file-awareness and identity fixes above.
            if "known_facts" in context:
                known_facts = context["known_facts"]
                if known_facts:
                    facts_str = ", ".join(f"{k}: {v}" for k, v in known_facts.items())
                    content = (
                        f"Known facts you've learned about this user so far: "
                        f"{facts_str}. These are current and come from the "
                        "user's own messages. Use them naturally, without "
                        "listing them unprompted. If asked something like "
                        "'who am I' or 'do you know me', share what you "
                        "actually know plainly and warmly (e.g. their name, "
                        "if you have it) — don't give a vague, evasive, or "
                        "philosophical non-answer about not having a 'self'. "
                        "Never invent facts about the user that are not in "
                        "that list; if something is missing, say you don't "
                        "know it yet."
                    )
                else:
                    content = (
                        "You don't know anything about this user yet — no "
                        "name or preferences have been shared. If asked "
                        "something like 'who am I', say plainly and warmly "
                        "that you don't know their name yet since they "
                        "haven't told you, and invite them to share it — "
                        "don't give a vague or philosophical non-answer "
                        "about not having a 'self'."
                    )
                messages.append({"role": "system", "content": content})

            if "history" in context:
                messages.extend(_trim_history(context["history"]))

        messages.append({"role": "user", "content": message})
        return messages

    # ─── Simple Ollama Calls (No Tools) ──────────────────────────────────────

    def _is_simple_greeting(self, message: str) -> bool:
        """Check if message is a simple greeting that doesn't need tool calling."""
        import re
        msg_lower = message.strip().lower()
        return bool(re.match(r"^(hi|hello|hey|yo|sup|wassup|howdy|greetings|hiya)[\s!.,]*$", msg_lower, re.IGNORECASE))

    def _call_ollama(self, message: str, context: dict = None) -> Optional[str]:
        """Non-streaming call — delegates to streaming and collects."""
        direct = self._direct_tool_answer(message, context)
        if direct is not None:
            return direct

        if not self._tools_enabled:
            return self._call_ollama_simple(self._build_messages(message, context))

        # Fast path for simple greetings — bypass tool calling loop
        if self._is_simple_greeting(message):
            return self._call_ollama_simple(self._build_messages(message, context))

        messages = self._build_messages(message, context)
        return self._call_ollama_with_tools(messages, context, stream=False)

    def _call_ollama_stream(self, message: str, context: dict = None) -> AsyncGenerator[str, None]:
        """Streaming call — delegates to tool calling loop if enabled."""
        direct = self._direct_tool_answer(message, context)
        if direct is not None:
            yield direct
            return

        messages = self._build_messages(message, context)

        if not self._tools_enabled:
            yield from self._call_ollama_simple_stream(messages)
            return

        # Fast path for simple greetings — bypass tool calling loop
        if self._is_simple_greeting(message):
            yield from self._call_ollama_simple_stream(messages)
            return

        yield from self._call_ollama_with_tools_stream(messages, context)

    def _call_ollama_simple(self, messages: List[Dict]) -> Optional[str]:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": self._generation_options(),
        }
        try:
            response = httpx.post(
                f"{OLLAMA_URL}/api/chat", json=payload,
                timeout=TOOL_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            data = response.json()
            return data.get("message", {}).get("content", "").strip()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else "error"
            log(f"Ollama returned HTTP {status}")
            return self._passage_fallback(messages)
        except httpx.ConnectError:
            log("Ollama connection failed — is Ollama running?")
            return self._passage_fallback(messages)
        except Exception as e:
            log(f"Ollama call failed: {type(e).__name__}")
            return self._passage_fallback(messages)

    def _call_ollama_simple_stream(self, messages: List[Dict]) -> AsyncGenerator[str, None]:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": self._generation_options(),
        }
        sent_any = False
        try:
            with httpx.stream(
                "POST", f"{OLLAMA_URL}/api/chat", json=payload,
                timeout=TOOL_TIMEOUT_SECONDS,
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        sent_any = True
                        yield chunk
                    if data.get("done"):
                        if data.get("done_reason") == "length":
                            yield _LENGTH_NOTICE
                        break
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else "error"
            log(f"Ollama streaming call returned HTTP {status}")
            fallback = None if sent_any else self._passage_fallback(messages)
            if fallback:
                yield fallback
            else:
                yield _MODEL_MISSING if status == 404 else _MODEL_GENERIC
        except httpx.TimeoutException:
            log("Ollama streaming call timed out")
            fallback = None if sent_any else self._passage_fallback(messages)
            yield fallback or _MODEL_TIMEOUT
        except httpx.ConnectError:
            log("Ollama connection failed — is Ollama running?")
            fallback = None if sent_any else self._passage_fallback(messages)
            yield fallback or _MODEL_UNREACHABLE
        except Exception as e:
            log(f"Ollama streaming call failed: {type(e).__name__}")
            fallback = None if sent_any else self._passage_fallback(messages)
            yield fallback or _MODEL_GENERIC

    # ─── Tool Calling Implementation ─────────────────────────────────────────

    def _extract_grounded_facts(self, messages: List[Dict], question: str) -> str:
        """Optional first pass for the extract-then-answer flow.

        This uses ordinary system/user messages only. It deliberately has no
        model-family chat tokens, so the same code works after a model swap.
        """
        context_text = "\n\n".join(
            str(item.get("content", ""))
            for item in messages
            if item.get("role") == "tool"
        )
        if not context_text.strip():
            return ""
        extraction_messages = [
            {
                "role": "system",
                "content": (
                    "Extract only the facts relevant to the question from the "
                    "supplied passages. Use a short factual list. If the "
                    "passages do not answer the question, say exactly that. "
                    "Do not add outside knowledge."
                ),
            },
            {
                "role": "user",
                "content": f"{context_text}\n\nQuestion: {question.strip()}",
            },
        ]
        return self._call_ollama_simple(extraction_messages) or ""

    @staticmethod
    def _remember_tools(context: dict, tools_used: List[str]) -> None:
        """Merge this turn's tool names into the context, never overwrite.

        A pre-answer search records `search_web` before the tool loop
        runs; replacing the list with the loop's (often empty) list would
        lose that provenance.
        """
        if context is None:
            return
        existing = context.setdefault("_tools_used", [])
        for name in tools_used:
            if name not in existing:
                existing.append(name)

    def _passage_fallback(self, messages: List[Dict]) -> Optional[str]:
        """A readable answer from search passages when the model fails.

        The search already ran, so its facts and links exist. Answering
        "I stopped" while holding them wastes a search slot and gives the
        user nothing. This is plain Markdown built from the tool's own
        text, never from model output.
        """
        for item in reversed(messages or []):
            # A pre-answer search arrives as a system passage; a tool
            # called by the model arrives as a tool result. Both count.
            if item.get("role") not in ("tool", "system"):
                continue
            content = str(item.get("content", ""))
            matches = list(_PASSAGE_RE.finditer(content))
            if not matches:
                continue
            lines = [
                "I couldn't finish the written summary in time, but the "
                "web search returned these sources:",
                "",
            ]
            for match in matches[:3]:
                title = (
                    match.group("title")
                    .strip()
                    .replace("[", "(")
                    .replace("]", ")")
                )
                snippet = " ".join(match.group("snippet").split())
                if len(snippet) > 240:
                    snippet = snippet[:237].rstrip() + "..."
                lines.append(
                    f"- [{title}]({match.group('url')}) - {snippet}"
                )
            lines.append("")
            lines.append(
                "Open a link for the full article, or ask me again for a "
                "shorter summary."
            )
            return "\n".join(lines)
        return None

    def _call_ollama_with_tools(self, messages: List[Dict], context: dict, stream: bool) -> str:
        """Non-streaming tool calling — collects all chunks from streaming version."""
        full_response = ""
        for chunk in self._call_ollama_with_tools_stream(messages, context):
            full_response += chunk
        return full_response

    def _call_ollama_with_tools_stream(
        self,
        messages: List[Dict],
        context: dict = None
    ) -> AsyncGenerator[str, None]:
        """
        Streaming tool calling loop:
        1. Send messages + tools to Ollama
        2. Stream content chunks immediately
        3. Accumulate tool_calls from streaming response
        4. Execute tools, add results to messages
        5. Loop until no more tool calls or max iterations reached
        """
        max_iterations = TOOL_CALL_MAX_ITERATIONS
        iteration = 0
        tools_used = []  # Track which tools were called for source classification

        while iteration < max_iterations:
            iteration += 1

            payload = {
                "model": self.model,
                "messages": messages,
                "stream": True,
                "tools": self._tool_schemas(context),
                "keep_alive": OLLAMA_KEEP_ALIVE,
                "options": self._generation_options(context),
            }

            tool_calls = []  # Accumulate tool calls across chunks
            accumulated_content = ""
            accumulated_tool_calls = []  # For building assistant message with tool_calls
            done_reason = ""
            finished_without_tools = False

            attempt = 0
            while True:
                attempt += 1
                try:
                    with httpx.stream(
                        "POST", f"{OLLAMA_URL}/api/chat", json=payload, timeout=TOOL_TIMEOUT_SECONDS
                    ) as response:
                        response.raise_for_status()

                        for line in response.iter_lines():
                            if not line:
                                continue
                            try:
                                data = json.loads(line)
                            except ValueError:
                                continue

                            # Handle streaming content
                            if "message" in data and "content" in data["message"]:
                                chunk = data["message"]["content"]
                                if chunk:
                                    accumulated_content += chunk
                                    yield chunk

                            # Handle tool calls (can arrive in chunks)
                            if "message" in data and "tool_calls" in data["message"]:
                                for tc in data["message"]["tool_calls"]:
                                    # Check if we already have this tool call (by id)
                                    existing = next((x for x in accumulated_tool_calls if x["id"] == tc["id"]), None)
                                    if existing:
                                        # Merge arguments (they stream in chunks)
                                        existing["function"]["arguments"] += tc["function"]["arguments"]
                                    else:
                                        accumulated_tool_calls.append(tc)

                            if data.get("done"):
                                # Final tool_calls for this iteration are in accumulated_tool_calls
                                done_reason = data.get("done_reason") or ""
                                tool_calls = accumulated_tool_calls
                                break
                    break

                except httpx.ConnectError:
                    # One immediate retry covers the common case of Ollama
                    # restarting or briefly refusing a connection. It only
                    # happens while nothing has been shown yet, so a retry
                    # can never duplicate part of an answer.
                    if (
                        attempt == 1
                        and not accumulated_content
                        and not accumulated_tool_calls
                    ):
                        log("Ollama connection failed; retrying once")
                        time.sleep(1.0)
                        continue
                    log("Ollama connection failed — is Ollama running?")
                    self._remember_tools(context, tools_used)
                    fallback = (
                        None if accumulated_content
                        else self._passage_fallback(messages)
                    )
                    yield fallback or _MODEL_UNREACHABLE
                    return
                except httpx.HTTPStatusError as e:
                    status = e.response.status_code if e.response is not None else "error"
                    log(f"Ollama tool calling returned HTTP {status}")
                    self._remember_tools(context, tools_used)
                    fallback = (
                        None if accumulated_content
                        else self._passage_fallback(messages)
                    )
                    if fallback:
                        yield fallback
                    else:
                        yield _MODEL_MISSING if status == 404 else _MODEL_GENERIC
                    return
                except httpx.TimeoutException:
                    log(f"Ollama tool calling timed out after {TOOL_TIMEOUT_SECONDS}s")
                    self._remember_tools(context, tools_used)
                    fallback = (
                        None if accumulated_content
                        else self._passage_fallback(messages)
                    )
                    yield fallback or _MODEL_TIMEOUT
                    return
                except Exception as e:
                    log(f"Ollama tool calling failed: {type(e).__name__}")
                    self._remember_tools(context, tools_used)
                    fallback = (
                        None if accumulated_content
                        else self._passage_fallback(messages)
                    )
                    yield fallback or _MODEL_GENERIC
                    return

            # If no tool calls, we're done
            if not tool_calls:
                if done_reason == "length":
                    yield _LENGTH_NOTICE
                finished_without_tools = True
                break

            # Add assistant message with tool_calls to conversation history
            messages.append({
                "role": "assistant",
                "content": accumulated_content,
                "tool_calls": tool_calls
            })

            # Execute each tool call
            for tc in tool_calls:
                tool_name = tc["function"]["name"]
                # Arguments may already be a dict (streaming) or JSON string (non-streaming)
                tool_args = tc["function"]["arguments"]
                if isinstance(tool_args, str):
                    try:
                        tool_args = json.loads(tool_args)
                    except json.JSONDecodeError:
                        tool_args = {}

                try:
                    result = execute_tool_sync(tool_name, tool_args, context)
                    tools_used.append(tool_name)
                except Exception as e:
                    log(f"Tool {tool_name} execution failed: {type(e).__name__}")
                    result = f"[error] Tool {tool_name} failed"

                # Add tool result to messages
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result
                })

            if EXTRACT_THEN_ANSWER and any(
                tc["function"]["name"] in ("search_web", "read_file")
                for tc in tool_calls
            ):
                question = next(
                    (
                        str(item.get("content", ""))
                        for item in reversed(messages)
                        if item.get("role") == "user"
                    ),
                    "",
                )
                facts = self._extract_grounded_facts(messages, question)
                if facts.strip():
                    # Discard the bulky tool output and answer only from the
                    # extracted facts. The question is again the final message.
                    final_messages = [
                        item
                        for item in messages
                        if item.get("role") in ("system", "user")
                    ]
                    final_messages.append({
                        "role": "system",
                        "content": (
                            "Answer using only these extracted facts. If they "
                            "do not contain the answer, say so.\n" + facts
                        ),
                    })
                    final_messages.append({"role": "user", "content": question})
                    yield from self._call_ollama_simple_stream(final_messages)
                    self._remember_tools(context, tools_used)
                    return

            # Continue loop — model will generate final answer with tool results

        # ── Post-hoc auto-search ────────────────────────────────────────
        # A 7B model often *narrates* a search ("I'll search for X")
        # instead of actually calling search_web. When that happens, run
        # the search ourselves and append the real results, so the user
        # never gets a dead-end "I couldn't find anything" answer.
        search_ran = "search_web" in (context or {}).get("_tools_used", []) or bool(
            (context or {}).get("_search_grounded")
        )
        # Post-hoc fires if no search ran, OR if a search ran but the
        # answer still sounds like a failure (model ignored the results).
        answer_sounds_failed = any(
            m in accumulated_content.lower()
            for m in (
                "couldn't", "could not", "unable", "can't", "cannot",
                "don't have", "do not have", "not sure", "i'll check",
                "i will check", "let me check", "i'll search", "i will search",
                "let me search", "searching for", "let me find",
                "right now", "try again later", "try again",
            )
        )
        should_posthoc = (
            finished_without_tools
            and accumulated_content
            and answer_sounds_failed
        )
        narration_markers = (
            "i'll search", "i will search", "let me search", "i'll check",
            "i will check", "i'll look", "i will look", "searching for",
            "let me find", "i'll find", "i will find", "let me check",
        )
        if should_posthoc:
            try:
                result = self._search_web_tool_sync(message, context=context)
            except Exception as e:
                log(f"Post-hoc search failed: {type(e).__name__}")
                result = ""
            if result and not result.startswith("[error]"):
                lowered = result.lower()
                if (
                    "couldn't get results" not in lowered
                    and "search limit" not in lowered
                    and "not configured" not in lowered
                ):
                    body = result
                    for marker in ("[search]", "[knowledge_base]"):
                        if body.startswith(marker):
                            body = body[len(marker):].strip()
                            break
                    if body:
                        block = (
                            "\n\n---\n"
                            "Here's what I found on the web:\n\n" + body
                        )
                        yield block
                        accumulated_content += block
                        self._remember_tools(context, ["search_web"])
                        auto_search_ran = True


            # Safety net: if the model never searched and its answer sounds
            # uncertain, offer the one-click search instead of leaving the
            # user with a dead end. Only short, uncertain answers get the
            # nudge so long thoughtful replies are not interrupted.
            search_ran = "search_web" in (context or {}).get("_tools_used", []) or bool(
                (context or {}).get("_search_grounded")
            )
            if (
                not search_ran
                and not auto_search_ran
                and accumulated_content
                and len(accumulated_content) <= 500
            ):
                lowered = accumulated_content.lower()
                uncertain_markers = (
                    "i couldn't", "i could not", "i'm unable", "i am unable",
                    "i can't", "i cannot", "i don't have", "i do not have",
                    "i don't know", "i do not know", "i'm not sure",
                    "i am not sure", "not sure", "i'll check", "i will check",
                    "i'll look", "i will look", "would you like me to",
                    "shall i", "let me know if",
                )
                if any(m in lowered for m in uncertain_markers) and not any(
                    offer in lowered
                    for offer in (
                        "would you like",
                        "shall i",
                        "let me know if",
                        "try a web search",
                        "try a search",
                        "want me to search",
                    )
                ):
                    nudge = (
                        "\n\n---\n"
                        "_I didn't search the web for this one. If you'd like "
                        "me to look it up, just say **search** and I'll check._"
                    )
                    yield nudge
                    accumulated_content += nudge

        # Store tools_used in context for source classification
        self._remember_tools(context, tools_used)

    # ─── Sync Tool Wrappers for Offline Rules Mode ──────────────────────────

    def _extract_memory_fact_sync(self, message: str):
        from backend.core.memory_rules import extract_memory_fact
        return extract_memory_fact(message)

    def _get_time_tool_sync(self) -> str:
        from backend.tools.time_tool import get_time_tool
        return get_time_tool()

    def _get_date_tool_sync(self) -> str:
        from backend.tools.time_tool import get_date_tool
        return get_date_tool()

    def _calculate_tool_sync(self, expression: str) -> str:
        from backend.tools.calc_tool import calculate_tool_sync
        return calculate_tool_sync(expression)

    def _record_source(self, context, tool_name: str, arguments: dict, result: str) -> str:
        """Record provenance for the offline-rule branches.

        The native tool loop records inside `execute_tool`; these direct
        calls bypass it, so they go through the same helper. A recording
        failure must never break an answer.
        """
        try:
            from backend.core.sources import record_tool_source
            record_tool_source(context, tool_name, arguments, result)
        except Exception as e:
            log(f"Source recording failed for {tool_name}: {type(e).__name__}")
        return result

    def _read_file_tool_sync(
        self, filename: str, question: str, user_id: str, context=None
    ) -> str:
        from backend.tools.file_tool import read_file_tool_sync
        result = read_file_tool_sync(filename, question, user_id)
        return self._record_source(
            context, "read_file", {"filename": filename, "question": question}, result
        )

    def _search_web_tool_sync(
        self, query: str, time_sensitive: bool = False, context=None
    ) -> str:
        from backend.tools.web_search_tool import search_web_tool_sync
        shared_cache = (context or {}).get("shared_cache_enabled", True)
        result = search_web_tool_sync(query, time_sensitive, shared_cache)
        return self._record_source(
            context,
            "search_web",
            {"query": query, "time_sensitive": time_sensitive},
            result,
        )

    def _get_weather_tool_sync(
        self, query: str, context=None, when: str = "now"
    ) -> str:
        from backend.tools.weather_tool import get_weather_tool_sync
        result = get_weather_tool_sync(query, when)
        return self._record_source(context, "get_weather", {"query": query}, result)

    # ─── Unimplemented Modes ────────────────────────────────────────────────

    def call_gpu_model(self, message: str):
        return "GPU_MODEL_NOT_CONNECTED_YET"

    def call_external_api(self, message: str):
        return "API_NOT_CONNECTED_YET"