"""
Request Queue for Cybertob AI Chat System

Manages concurrent AI requests by queueing them and processing sequentially.
Provides real-time status updates (position, estimated wait) via SSE.
"""

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import AsyncGenerator, Awaitable, Callable, Dict, List, Optional
from queue import Queue, Empty

from backend.core.logger import log


class RequestStatus(Enum):
    """Status of a queued request."""
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class QueuedRequest:
    """A request waiting in the queue."""
    request_id: str
    user_id: str
    message: str
    is_streaming: bool
    conversation_id: Optional[int] = None
    regenerate_from_message_id: Optional[int] = None
    model: Optional[str] = None
    persona: Optional[str] = None
    tier: Optional[str] = None
    local_only: bool = False
    status: RequestStatus = RequestStatus.QUEUED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    result_queue: Queue = field(default_factory=Queue)
    error: Optional[str] = None
    chunk_queue: Queue = field(default_factory=Queue)
    stream_complete: bool = False


@dataclass
class QueueStats:
    """Current queue statistics for status updates."""
    position: int
    total_queued: int
    processing: bool
    estimated_wait_seconds: float
    current_request_id: Optional[str] = None


class RequestQueue:
    """Thread-safe FIFO queue; one GPU request is processed at a time."""

    def __init__(
        self,
        processor: Callable[
            [str, str, bool, Optional[int], Optional[int]],
            Awaitable[AsyncGenerator[str, None]],
        ],
    ):
        """processor(message, user_id, is_streaming, conversation_id, regenerate_id)."""
        self._processor = processor
        self._queue: Queue = Queue()
        self._requests: Dict[str, QueuedRequest] = {}
        self._lock = threading.RLock()

        self._processing = False
        self._current_request_id: Optional[str] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._processing_times: List[float] = []
        self._max_history = 50

        self._subscribers: Dict[str, List[asyncio.Queue]] = {}
        self._subscriber_lock = threading.Lock()

    def enqueue(
        self,
        user_id: str,
        message: str,
        is_streaming: bool = True,
        conversation_id: Optional[int] = None,
        regenerate_from_message_id: Optional[int] = None,
        model: Optional[str] = None,
        persona: Optional[str] = None,
        tier: Optional[str] = None,
        local_only: bool = False,
    ) -> str:
        """Add a request and return its opaque request ID."""
        request_id = str(uuid.uuid4())[:8]
        request = QueuedRequest(
            request_id=request_id,
            user_id=user_id,
            message=message,
            is_streaming=is_streaming,
            conversation_id=conversation_id,
            regenerate_from_message_id=regenerate_from_message_id,
            model=model,
            persona=persona,
            tier=tier,
            local_only=local_only,
        )

        with self._lock:
            self._requests[request_id] = request
            self._queue.put(request_id)
            self._notify_status(user_id)

        log(f"Request {request_id} enqueued for user {user_id} (streaming={is_streaming})")
        return request_id

    def get_status(self, request_id: str) -> Optional[QueueStats]:
        """Get current queue status for a request."""
        with self._lock:
            request = self._requests.get(request_id)
            if not request:
                return None

            position = 0
            total_queued = 0
            for rid in list(self._queue.queue):
                req = self._requests.get(rid)
                if req and req.status == RequestStatus.QUEUED:
                    total_queued += 1
                    if rid == request_id:
                        position = total_queued

            if self._current_request_id == request_id:
                position = 0
                processing = True
            else:
                processing = False

            est_wait = self._estimate_wait_time(position)
            return QueueStats(
                position=position,
                total_queued=total_queued,
                processing=processing,
                estimated_wait_seconds=est_wait,
                current_request_id=self._current_request_id,
            )

    def get_status_dict(self, request_id: str) -> Optional[dict]:
        """Get status as a dictionary (for API responses)."""
        stats = self.get_status(request_id)
        if not stats:
            return None
        request = self._requests.get(request_id)
        if not request:
            return None

        return {
            "request_id": request_id,
            "user_id": request.user_id,
            "conversation_id": request.conversation_id,
            "regenerate_from_message_id": request.regenerate_from_message_id,
            "status": request.status.value,
            "position": stats.position,
            "total_queued": stats.total_queued,
            "processing": stats.processing,
            "estimated_wait_seconds": stats.estimated_wait_seconds,
            "current_request_id": stats.current_request_id,
        }

    def get_user_status(self, user_id: str) -> List[dict]:
        """Get status of all requests for a user."""
        with self._lock:
            user_requests = [
                r for r in self._requests.values()
                if r.user_id == user_id and r.status in (
                    RequestStatus.QUEUED, RequestStatus.PROCESSING, RequestStatus.COMPLETED
                )
            ]

        result = []
        for req in user_requests:
            status_dict = self.get_status_dict(req.request_id)
            if status_dict:
                result.append(status_dict)
        return result

    def _estimate_wait_time(self, position: int) -> float:
        if not self._processing_times:
            return position * 10.0
        avg_time = sum(self._processing_times) / len(self._processing_times)
        return position * avg_time * 1.2

    def _record_processing_time(self, duration: float):
        self._processing_times.append(duration)
        if len(self._processing_times) > self._max_history:
            self._processing_times.pop(0)

    def get_result(self, request_id: str, timeout: float = 0.1) -> Optional[str]:
        request = self._requests.get(request_id)
        if not request:
            return "__ERROR__:Request not found"
        try:
            return request.result_queue.get(timeout=timeout)
        except Empty:
            return None

    def wait_for_completion(self, request_id: str, timeout: float = 300.0) -> bool:
        request = self._requests.get(request_id)
        if not request:
            return False
        start = time.time()
        while time.time() - start < timeout:
            if request.status in (RequestStatus.COMPLETED, RequestStatus.FAILED, RequestStatus.CANCELLED):
                return True
            time.sleep(0.1)
        return False

    def cancel(self, request_id: str) -> bool:
        """Cancel a queued request (if not yet processing)."""
        with self._lock:
            request = self._requests.get(request_id)
            if not request:
                return False
            if request.status == RequestStatus.QUEUED:
                request.status = RequestStatus.CANCELLED
                request.result_queue.put("__ERROR__:Request cancelled")
                request.chunk_queue.put("__ERROR__:Request cancelled")
                self._notify_status(request.user_id)
                return True
            return False

    def subscribe(self, user_id: str) -> asyncio.Queue:
        queue = asyncio.Queue()
        with self._subscriber_lock:
            if user_id not in self._subscribers:
                self._subscribers[user_id] = []
            self._subscribers[user_id].append(queue)
        return queue

    def unsubscribe(self, user_id: str, queue: asyncio.Queue):
        with self._subscriber_lock:
            if user_id in self._subscribers:
                self._subscribers[user_id].remove(queue)
                if not self._subscribers[user_id]:
                    del self._subscribers[user_id]

    def _notify_status(self, user_id: str):
        stats = None
        for req in self._requests.values():
            if req.user_id == user_id and req.status in (RequestStatus.QUEUED, RequestStatus.PROCESSING):
                stats = self.get_status_dict(req.request_id)
                break
        if not stats:
            return
        with self._subscriber_lock:
            for q in self._subscribers.get(user_id, []):
                try:
                    q.put_nowait(stats)
                except asyncio.QueueFull:
                    pass

    def _notify_all_subscribers(self):
        with self._subscriber_lock:
            user_ids = list(self._subscribers.keys())
        for user_id in user_ids:
            self._notify_status(user_id)

    # ==================== Worker Thread ====================

    def start(self):
        if self._worker_thread and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker_thread.start()
        log("Request queue worker started")

    def stop(self):
        self._stop_event.set()
        if self._worker_thread:
            self._worker_thread.join(timeout=5.0)
        log("Request queue worker stopped")

    def _worker_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        while not self._stop_event.is_set():
            try:
                try:
                    request_id = self._queue.get(timeout=1.0)
                except Empty:
                    continue

                request = self._requests.get(request_id)
                if not request:
                    continue
                if request.status == RequestStatus.CANCELLED:
                    self._queue.task_done()
                    continue

                self._process_request(loop, request)
                self._queue.task_done()
            except Exception as e:
                log(f"Queue worker error: {type(e).__name__}", level="error")

        loop.close()

    def _process_request(self, loop: asyncio.AbstractEventLoop, request: QueuedRequest):
        with self._lock:
            self._processing = True
            self._current_request_id = request.request_id
            request.status = RequestStatus.PROCESSING
            request.started_at = time.time()

        self._notify_status(request.user_id)
        log(f"Processing request {request.request_id} for user {request.user_id}")

        try:
            async def run_processor():
                async for chunk in self._processor(
                    request.message,
                    request.user_id,
                    request.is_streaming,
                    request.conversation_id,
                    request.regenerate_from_message_id,
                    request.model,
                    request.persona,
                    request.tier,
                    request.local_only,
                ):
                    if request.is_streaming:
                        request.chunk_queue.put(chunk)
                    else:
                        request.result_queue.put(chunk)

                if request.is_streaming:
                    request.chunk_queue.put("__STREAM_COMPLETE__")
                else:
                    request.result_queue.put("__STREAM_COMPLETE__")

            loop.run_until_complete(run_processor())
            request.status = RequestStatus.COMPLETED

        except Exception as e:
            log(f"Request {request.request_id} failed: {type(e).__name__}", level="error")
            request.status = RequestStatus.FAILED
            request.error = "The request could not be completed"
            # Streaming clients consume chunk_queue, not result_queue. Both
            # channels must receive the failure or the browser waits forever.
            request.result_queue.put(f"__ERROR__:{request.error}")
            request.chunk_queue.put(f"__ERROR__:{request.error}")

        finally:
            request.completed_at = time.time()
            duration = request.completed_at - request.started_at
            self._record_processing_time(duration)
            with self._lock:
                self._processing = False
                self._current_request_id = None
            self._notify_status(request.user_id)
            self._cleanup_old_requests()

    def _cleanup_old_requests(self):
        cutoff = time.time() - 3600
        to_remove = []
        for req_id, req in self._requests.items():
            if req.status in (RequestStatus.COMPLETED, RequestStatus.FAILED, RequestStatus.CANCELLED):
                if req.completed_at and req.completed_at < cutoff:
                    to_remove.append(req_id)
        for req_id in to_remove:
            del self._requests[req_id]

    def get_queue_info(self) -> dict:
        with self._lock:
            queued = sum(1 for r in self._requests.values() if r.status == RequestStatus.QUEUED)
            processing = 1 if self._processing else 0
            return {
                "queued": queued,
                "processing": processing,
                "total_tracked": len(self._requests),
                "avg_processing_time": (
                    sum(self._processing_times) / len(self._processing_times)
                    if self._processing_times else 0
                ),
            }


# Global queue instance
_queue: Optional[RequestQueue] = None


def init_request_queue(processor):
    """Initialize the global request queue."""
    global _queue
    _queue = RequestQueue(processor)
    _queue.start()


def shutdown_request_queue():
    """Shutdown the global request queue."""
    global _queue
    if _queue:
        _queue.stop()
        _queue = None


def get_queue() -> RequestQueue:
    """Get the global request queue instance."""
    if _queue is None:
        raise RuntimeError("Request queue not initialized")
    return _queue
