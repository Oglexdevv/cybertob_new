# 🧠 Tool: Read File
# Wrapper around existing file question handling for tool calling

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

from backend.core.file_store import get_user_uploads, get_extraction_status
from backend.core.logger import log
from backend.core.retrieval import grounded_prompt, select_relevant_chunks

# Thread pool for running sync wrappers in isolated event loops
_sync_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sync_file_")


def _run_async_in_thread(coro):
    """Run an async coroutine in a separate thread with its own event loop."""
    def run_in_new_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    future = _sync_executor.submit(run_in_new_loop)
    return future.result()


def _build_file_prompt(filename: str, text: str, question: str) -> str:
    passages = select_relevant_chunks(text, question)
    return grounded_prompt(question, passages, f'file "{filename}"')


def _file_unreadable_message(filename: str, status: str) -> str:
    if status == "unsupported":
        return (
            f'[file] I found a file called "{filename}", but I can\'t read its '
            "content yet — that works for text, PDF, and Word documents; "
            "image files aren't supported yet."
        )
    if status == "empty":
        return f'[file] The file "{filename}" appears to be empty — there\'s nothing in it for me to read.'
    return (
        f'[file] I found a file called "{filename}", but something went wrong '
        "reading its content — it may be corrupted or in an unexpected format."
    )


def _find_matching_file(user_id: str, filename: str):
    """Find a file matching the given filename (with or without extension)."""
    from backend.core.file_store import get_user_uploads

    lowered = filename.lower()
    uploads = get_user_uploads(user_id)

    for upload_id, fname in uploads:
        fname_lower = fname.lower()
        name_no_ext = fname_lower.rsplit(".", 1)[0]

        if len(name_no_ext) < 3:
            continue

        if fname_lower == lowered or name_no_ext == lowered:
            return upload_id, fname
        if lowered in fname_lower or lowered in name_no_ext:
            return upload_id, fname
        if fname_lower in lowered or name_no_ext in lowered:
            return upload_id, fname

    return None


async def read_file_tool(filename: str, question: str, user_id: str) -> str:
    """
    Read content of an uploaded file and answer a question about it.
    Returns formatted answer string with [file] prefix for source tracking.
    """
    # Try exact match first
    match = _find_matching_file(user_id, filename)

    if not match:
        # Try vague reference - get most recent upload
        uploads = get_user_uploads(user_id)
        if uploads:
            match = uploads[0]
        else:
            return f"[file] I couldn't find a file matching '{filename}' in your uploads."

    upload_id, fname = match
    text, status = get_extraction_status(upload_id)

    if status != "ok" or not text:
        return _file_unreadable_message(fname, status)

    # Keep the tool result model-neutral: selected passages first and the
    # question last. Offline rules show the passages directly; a real model
    # receives the same grounded context without a model-family template.
    prompt = _build_file_prompt(fname, text, question)
    return f"[file] {prompt}"


# Synchronous wrapper for non-streaming contexts
def read_file_tool_sync(filename: str, question: str, user_id: str) -> str:
    """Sync wrapper for non-streaming contexts. Runs in a separate thread with its own event loop."""
    return _run_async_in_thread(read_file_tool(filename, question, user_id))