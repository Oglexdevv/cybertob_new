# 🧠 Test setup
#
# Runs before every test. Points Cybertob at a throwaway test database
# instead of the real one, so running tests never touches or deletes
# real user data.

import os
import sys
import tempfile

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DB_PATH"] = _tmp_db.name
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp()
os.environ["LOG_FILE"] = os.path.join(
    tempfile.mkdtemp(), "cybertob-test.log"
)

os.environ["VECTOR_DB_PATH"] = tempfile.mkdtemp()
os.environ["EMBEDDING_MODEL"] = "nomic-embed-text"
os.environ["OLLAMA_URL"] = "http://localhost:11434"

# Force every setting that touches an EXTERNAL service to a known test value.
os.environ["AI_MODE"] = "offline_rules"
# Never load a real model during tests, even if a test switches AI_MODE.
os.environ["OLLAMA_WARMUP_ENABLED"] = "false"
os.environ["SEARXNG_URL"] = ""
os.environ["SEARCH_DAILY_LIMIT"] = "30"
os.environ["SEARCH_CACHE_HOURS"] = "24"
os.environ["WEATHER_CACHE_MINUTES"] = "30"
os.environ["WEATHER_ENABLED"] = "false"
os.environ["WEATHER_REMOTE_GEOCODING"] = "false"
os.environ["SIGNUP_ENABLED"] = "true"
os.environ["SIGNUP_INVITE_CODE"] = ""
os.environ["REQUIRE_INVITE_CODE"] = "false"
os.environ["INVITE_CODE_EXPIRE_DAYS"] = "14"
os.environ["LOGIN_LOCKOUT_THRESHOLD"] = "8"
os.environ["LOGIN_LOCKOUT_MINUTES"] = "15"
os.environ["LOGIN_LOCKOUT_ACCOUNT_THRESHOLD"] = "50"
os.environ["MAX_ACTIVE_SESSIONS_PER_USER"] = "10"
os.environ["PRIVATE_BETA_NOINDEX"] = "true"
os.environ["SECURITY_CONTACT_EMAIL"] = ""
os.environ["VERIFICATION_ENABLED"] = "false"
os.environ["VERIFICATION_MIN_SOURCES"] = "2"
os.environ["VERIFICATION_CONSENSUS_THRESHOLD"] = "0.6"
os.environ["VERIFICATION_MIN_CONFIDENCE"] = "0.7"
os.environ["VERIFICATION_SEARCH_VARIATIONS"] = "1"
os.environ["VERIFICATION_TIMEOUT_SECONDS"] = "15"
os.environ["CHAT_RATE_LIMIT_PER_MINUTE"] = "100000"
os.environ["USER_DAILY_MESSAGE_LIMIT"] = "0"
os.environ["GLOBAL_DAILY_MESSAGE_LIMIT"] = "0"
os.environ["MAX_PENDING_REQUESTS_PER_USER"] = "100"
os.environ["MAX_PENDING_REQUESTS_GLOBAL"] = "0"
os.environ["MAX_UPLOADS_PER_USER"] = "0"
os.environ["ACCESS_TOKEN_EXPIRE_MINUTES"] = "15"
os.environ["MAX_REQUEST_BODY_MB"] = "10"
os.environ["SKIP_BREACH_CHECK"] = "1"
os.environ["BACKUP_ENCRYPTION_KEY"] = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
os.environ["DEBUG"] = "false"
os.environ["API_DOMAIN"] = ""
os.environ["REFRESH_COOKIE_SECURE"] = "false"
os.environ["AUDIT_LOG_RETENTION_DAYS"] = "90"
os.environ["KNOWLEDGE_BASE_RETENTION_DAYS"] = "90"
os.environ["VERIFICATION_RETENTION_DAYS"] = "90"
os.environ["MESSAGE_USAGE_RETENTION_DAYS"] = "35"
os.environ["TURNSTILE_ENABLED"] = "false"
os.environ["TURNSTILE_SITE_KEY"] = ""
os.environ["TURNSTILE_SECRET_KEY"] = ""
os.environ["REQUIRE_2FA"] = "false"
os.environ["MODEL_PICKER_ENABLED"] = "false"
os.environ["MODEL_TIERS_ENABLED"] = "true"
os.environ["MODEL_TIER_FAST_MAX_TOKENS"] = "256"
os.environ["MODEL_TIER_DEEP_MAX_TOKENS"] = "1024"
os.environ["PERSONAS_ENABLED"] = "true"
os.environ["DEFAULT_PERSONA"] = "assistant"
os.environ["LOCAL_ONLY_MODE_ENABLED"] = "true"
os.environ["EXTRACT_THEN_ANSWER"] = "false"
os.environ["SEARCH_RESULT_COUNT"] = "4"
os.environ["SEARCH_FETCH_PAGES"] = "false"
os.environ["FILE_CHUNK_SIZE"] = "1200"
os.environ["FILE_CHUNK_OVERLAP"] = "150"
os.environ["FILE_MAX_CHUNKS"] = "3"
os.environ["MEMORY_FACT_LIMIT"] = "4"
os.environ["LOG_TOTAL_MAX_MB"] = "20"
os.environ["SYSTEM_PROMPT_PATH"] = "backend/prompts/system.md"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient
from backend.main import app
from backend.routes.auth import limiter
from backend.core.db import init_db

limiter.enabled = False


@pytest.fixture(autouse=True, scope="session")
def _init_test_db():
    """Initialize test database tables."""
    init_db()
    yield


@pytest.fixture(autouse=True, scope="session")
def _init_request_queue():
    """Initialize request queue with mock processor for tests."""
    from backend.core.request_queue import init_request_queue, shutdown_request_queue
    from backend.core.brain import generate_response, generate_response_stream
    from backend.core.vector_memory import shutdown as shutdown_vector_memory

    async def mock_processor(
        message: str,
        user_id: str,
        is_streaming: bool,
        conversation_id=None,
        regenerate_from_message_id=None,
        model=None,
        persona=None,
        tier=None,
        local_only=False,
    ):
        """Use the real Brain with the same thread options as production."""
        if is_streaming:
            for chunk in generate_response_stream(
                message,
                user_id,
                conversation_id=conversation_id,
                regenerate_from_message_id=regenerate_from_message_id,
                model=model,
                persona=persona,
                tier=tier,
                local_only=local_only,
            ):
                yield chunk
        else:
            result = generate_response(
                message,
                user_id,
                conversation_id=conversation_id,
                regenerate_from_message_id=regenerate_from_message_id,
                model=model,
                persona=persona,
                tier=tier,
                local_only=local_only,
            )
            if isinstance(result, tuple):
                yield result
            else:
                yield result

    init_request_queue(mock_processor)
    yield
    shutdown_request_queue()
    shutdown_vector_memory()


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client
