# 🧠 Sync Utilities
# Helper to run async functions in synchronous contexts (like tests)
# without conflicting with an existing event loop.

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Coroutine, TypeVar

T = TypeVar("T")

# Thread pool for running async functions in isolated event loops
_sync_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sync-async-")


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    """
    Run an async coroutine in a separate thread with its own event loop.
    This avoids conflicts with any running event loop in the current thread
    (e.g., in FastAPI test client or pytest-asyncio).
    """
    result_container: dict = {"result": None, "error": None}

    def run_in_thread():
        try:
            # Create a brand new event loop for this thread
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result_container["result"] = loop.run_until_complete(coro)
            finally:
                loop.close()
        except Exception as e:
            result_container["error"] = e

    future = _sync_executor.submit(run_in_thread)
    future.result()  # Wait for completion

    if result_container["error"]:
        raise result_container["error"]
    return result_container["result"]


def shutdown_sync_executor():
    """Shutdown the thread pool (call on app shutdown)."""
    _sync_executor.shutdown(wait=True)