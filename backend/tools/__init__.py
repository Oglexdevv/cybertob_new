# 🧠 Tool Registry
# Central registry of all available tools for AIEngine

import inspect

from backend.tools.web_search_tool import search_web_tool, search_web_tool_sync
from backend.tools.file_tool import read_file_tool, read_file_tool_sync
from backend.tools.time_tool import get_time_tool, get_date_tool
from backend.tools.calc_tool import calculate_tool, calculate_tool_sync
from backend.tools.memory_tool import remember_fact_tool, remember_fact_tool_sync, extract_and_remember_tool, extract_and_remember_tool_sync
from backend.tools.weather_tool import get_weather_tool, get_weather_tool_sync
from backend.tools.vector_memory_tool import search_vector_memory_tool, search_vector_memory_tool_sync
from backend.tools.utility_tool import (
    convert_units_tool,
    convert_units_tool_sync,
    date_math_tool,
    date_math_tool_sync,
)
from backend.tools.page_tool import read_url_tool, read_url_tool_sync


# Tool schemas for Ollama (JSON Schema format)
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": "Search the web for current information. Use for recent events, live facts, or anything after your training data. Do not search for timeless facts you already know.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query, e.g. 'who won the 2024 election'"},
                    "time_sensitive": {"type": "boolean", "description": "If true, restrict results to the last week for fresher news/current events. Use for 'latest news', 'recent updates', 'what happened recently', etc."}
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read content of a file the user uploaded. Use when user asks about a specific file or references 'my file', 'the document', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Exact filename or partial name (e.g. 'maths.txt' or 'maths')"},
                    "question": {"type": "string", "description": "What the user wants to know about the file"}
                },
                "required": ["filename", "question"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather or a daily forecast for a location. Use when the user asks about weather, temperature, forecast, or conditions in a city or area. For a question about tomorrow, the weekend or a named day, set `when`.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Location query, e.g. 'London', 'New York, US', 'Tokyo, Japan'"},
                    "when": {"type": "string", "description": "Optional day: 'today', 'tomorrow', 'weekend', or a weekday name such as 'friday'. Omit for current conditions."}
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Get current local time. Use ONLY when user explicitly asks 'what time is it' or similar.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_date",
            "description": "Get today's date. Use ONLY when user explicitly asks 'what is today's date' or similar.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": "Evaluate a mathematical expression. Use ONLY for explicit calculation requests like 'calc 2+2' or 'what is 15*4'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "Math expression, e.g. '(2+3)*4'"}
                },
                "required": ["expression"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "remember_fact",
            "description": "Store a fact the user explicitly tells you to remember (e.g. 'my name is Alex', 'I like pizza').",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Fact category, e.g. 'name', 'food_preference'"},
                    "value": {"type": "string", "description": "The fact value"}
                },
                "required": ["key", "value"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "extract_and_remember",
            "description": "Extract a memory fact from a natural language message and store it (e.g. 'my name is Alex' -> remember name='Alex').",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "User's message to extract facts from"}
                },
                "required": ["message"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_vector_memory",
            "description": "Search your long-term conversation memory for semantically similar past conversations. Use when the user asks about something they mentioned before, refers to 'what we discussed earlier', 'what did I say about X', or when you need context from earlier in the conversation that isn't in the recent history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for in past conversations, e.g. 'my favorite color' or 'project deadline'"},
                    "limit": {"type": "integer", "description": "Maximum number of results to return (default 5)", "default": 5}
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "date_math",
            "description": "Do exact calendar arithmetic: days until a date, days between two dates, the date after a number of days, or the weekday of a date. Use instead of guessing when the answer depends on exact calendar rules.",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["days_until", "days_between", "add_days", "weekday"],
                        "description": "Which calculation to perform."
                    },
                    "date": {"type": "string", "description": "First date as YYYY-MM-DD or '25 December 2026'. For add_days, the starting date; leave empty for today."},
                    "end_date": {"type": "string", "description": "Second date, only for days_between."},
                    "days": {"type": "integer", "description": "Number of days to add (negative goes back), only for add_days."}
                },
                "required": ["operation"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "convert_units",
            "description": "Convert a number between units of length, mass, volume, speed, data size or temperature. Use for exact unit conversions instead of computing them in your head.",
            "parameters": {
                "type": "object",
                "properties": {
                    "value": {"type": "number", "description": "The number to convert."},
                    "from_unit": {"type": "string", "description": "Source unit, e.g. 'miles', 'kg', 'C'."},
                    "to_unit": {"type": "string", "description": "Target unit, e.g. 'km', 'pounds', 'F'."}
                },
                "required": ["value", "from_unit", "to_unit"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_url",
            "description": "Read a web page and return its main text. Use when the user pastes a link or asks you to summarise, check or extract information from a specific URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The full http(s) URL to read."}
                },
                "required": ["url"]
            }
        }
    }
]


# Tool executor mapping
TOOL_EXECUTORS = {
    "search_web": search_web_tool,
    "read_file": read_file_tool,
    "get_weather": get_weather_tool,
    "get_time": get_time_tool,
    "get_date": get_date_tool,
    "calculate": calculate_tool,
    "remember_fact": remember_fact_tool,
    "extract_and_remember": extract_and_remember_tool,
    "search_vector_memory": search_vector_memory_tool,
    "date_math": date_math_tool,
    "convert_units": convert_units_tool,
    "read_url": read_url_tool,
}

# Sync executors for non-streaming contexts
TOOL_EXECUTORS_SYNC = {
    "search_web": search_web_tool_sync,
    "read_file": read_file_tool_sync,
    "get_weather": get_weather_tool_sync,
    "get_time": get_time_tool,
    "get_date": get_date_tool,
    "calculate": calculate_tool_sync,
    "remember_fact": remember_fact_tool_sync,
    "extract_and_remember": extract_and_remember_tool_sync,
    "search_vector_memory": search_vector_memory_tool_sync,
    "date_math": date_math_tool_sync,
    "convert_units": convert_units_tool_sync,
    "read_url": read_url_tool_sync,
}


# Source classification mapping (for UI badges)
TOOL_SOURCE_MAP = {
    "search_web": "search",
    "read_file": "file",
    "get_weather": "search",  # Weather uses external API, classified as search
    "get_time": "chat",
    "get_date": "chat",
    "calculate": "chat",
    "remember_fact": "chat",
    "extract_and_remember": "chat",
    "search_vector_memory": "chat",  # Internal memory search
    "date_math": "chat",
    "convert_units": "chat",
    "read_url": "web",
}


async def execute_tool(tool_name: str, arguments: dict, context: dict = None) -> str:
    """Execute a tool and record what it actually consulted.

    Recording lives here, not in each tool, so native tool calling and the
    offline test rules produce the same provenance. A failed tool call must
    not appear as a source in the answer.
    """
    result = await _execute_tool_inner(tool_name, arguments, context)
    if isinstance(result, str) and not result.startswith("[error]"):
        from backend.core.sources import record_tool_source
        record_tool_source(context, tool_name, arguments, result)
    return result


async def _execute_tool_inner(tool_name: str, arguments: dict, context: dict = None) -> str:
    """Execute a tool by name with given arguments.

    Some tools are plain functions and some are coroutines. Calling
    `await` unconditionally used to raise on every sync tool (calculate,
    get_time, get_date, remember_fact and the memory search), so a model
    that followed the instruction to call them got an error instead of an
    answer. Awaiting only what is awaitable fixes that without forcing
    every tool to adopt the same shape.
    """
    # Defence in depth: the schema is already filtered in local-only mode,
    # but a model can still emit a tool name it was not offered. Blocking at
    # the executor is what makes the local-only promise real.
    if (context or {}).get("local_only") and tool_name in (
        "search_web",
        "get_weather",
        "read_url",
    ):
        return f"[error] Local-only mode is on; {tool_name} is unavailable"

    executor = TOOL_EXECUTORS.get(tool_name)
    if not executor:
        return f"[error] Unknown tool: {tool_name}"

    # Inject user_id from context for tools that need it
    if tool_name in ("read_file", "remember_fact", "extract_and_remember", "search_vector_memory"):
        user_id = context.get("user_id") if context else None
        if not user_id:
            return f"[error] Missing user_id for {tool_name}"
        if tool_name == "read_file":
            result = executor(arguments.get("filename", ""), arguments.get("question", ""), user_id)
        elif tool_name == "remember_fact":
            result = executor(arguments.get("key", ""), arguments.get("value", ""), user_id)
        elif tool_name == "extract_and_remember":
            result = executor(arguments.get("message", ""), user_id)
        else:  # search_vector_memory
            result = executor(arguments.get("query", ""), user_id, arguments.get("limit", 5))
        return await result if inspect.isawaitable(result) else result

    # Tools without user_id
    if tool_name == "search_web":
        deep = str((context or {}).get("tier", "")).lower() == "deep"
        result = executor(
            arguments.get("query", ""),
            arguments.get("time_sensitive", False),
            (context or {}).get("shared_cache_enabled", True),
            deep,
        )
    elif tool_name == "get_weather":
        result = executor(
            arguments.get("query", ""),
            arguments.get("when", "now"),
        )
    elif tool_name == "calculate":
        result = executor(arguments.get("expression", ""))
    elif tool_name == "date_math":
        result = executor(
            arguments.get("operation", ""),
            arguments.get("date", ""),
            arguments.get("end_date", ""),
            arguments.get("days", 0),
        )
    elif tool_name == "convert_units":
        result = executor(
            arguments.get("value", 0),
            arguments.get("from_unit", ""),
            arguments.get("to_unit", ""),
        )
    elif tool_name == "read_url":
        result = executor(arguments.get("url", ""))
    else:
        return f"[error] Tool {tool_name} not fully implemented"

    return await result if inspect.isawaitable(result) else result


def execute_tool_sync(tool_name: str, arguments: dict, context: dict = None) -> str:
    """Sync wrapper for non-streaming contexts."""
    import asyncio
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(execute_tool(tool_name, arguments, context))


def get_tool_source(tool_name: str) -> str:
    """Get source classification for a tool."""
    return TOOL_SOURCE_MAP.get(tool_name, "chat")