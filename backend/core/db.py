import sqlite3
from backend.core.config import DB_PATH


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    # Wait instead of raising "database is locked" when two writes meet.
    # The default connect timeout is already 5s; making it explicit keeps
    # that guarantee if the connection code changes later.
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # WAL lets readers continue while one writer commits. Without it, a
    # chat write and a login/audit write can block each other at the
    # wrong moment and surface as a 500. It is persistent per database
    # file, so setting it here is enough.
    cursor.execute("PRAGMA journal_mode = WAL")

    # 🧠 USERS TABLE
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY,
        password TEXT,
        totp_secret TEXT,
        totp_enabled INTEGER NOT NULL DEFAULT 0,
        last_totp_counter INTEGER,
        role TEXT NOT NULL DEFAULT 'user',
        shared_cache_enabled INTEGER NOT NULL DEFAULT 1,
        -- 0 means "show the welcome guide once". create_user() writes 0
        -- explicitly; the migration in schema_extensions treats accounts
        -- that existed before this column as already onboarded.
        onboarding_seen INTEGER NOT NULL DEFAULT 0
    )
    """)

    # Migration: Add TOTP columns to existing users table
    cursor.execute("PRAGMA table_info(users)")
    columns = [row[1] for row in cursor.fetchall()]
    if "totp_secret" not in columns:
        cursor.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
    if "totp_enabled" not in columns:
        cursor.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")
    if "backup_codes" not in columns:
        cursor.execute("ALTER TABLE users ADD COLUMN backup_codes TEXT")
    if "last_totp_counter" not in columns:
        # Highest TOTP time-step already accepted for this account. Used
        # to reject a code replayed inside its 30-second validity window.
        cursor.execute("ALTER TABLE users ADD COLUMN last_totp_counter INTEGER")

    # 🧠 REFRESH TOKENS TABLE
    #
    # Stores active refresh tokens with their JTI (JWT ID) for rotation
    # and reuse detection. When a refresh token is used:
    # - If it's the first use: mark revoked, issue new token (rotation)
    # - If it's already revoked: REUSE DETECTED — revoke ALL user's tokens
    #   (potential token theft) and force re-login
    #
    # Session/device management columns:
    # - device_name: user-friendly name (e.g., "Chrome on Windows")
    # - user_agent: raw User-Agent string from the request
    # - ip_address: IP address when token was created
    # - last_used_at: timestamp of last refresh token use
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS refresh_tokens (
        jti TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        expires_at TEXT NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0,
        replaced_by_jti TEXT,
        device_name TEXT,
        user_agent TEXT,
        ip_address TEXT,
        last_used_at TEXT
    )
    """)

    # Migration: Add missing columns to existing refresh_tokens table (for existing databases)
    # SQLite doesn't support IF NOT EXISTS for ALTER TABLE ADD COLUMN, so we check first
    cursor.execute("PRAGMA table_info(refresh_tokens)")
    columns = [row[1] for row in cursor.fetchall()]
    if "device_name" not in columns:
        cursor.execute("ALTER TABLE refresh_tokens ADD COLUMN device_name TEXT")
    if "user_agent" not in columns:
        cursor.execute("ALTER TABLE refresh_tokens ADD COLUMN user_agent TEXT")
    if "ip_address" not in columns:
        cursor.execute("ALTER TABLE refresh_tokens ADD COLUMN ip_address TEXT")
    if "last_used_at" not in columns:
        cursor.execute("ALTER TABLE refresh_tokens ADD COLUMN last_used_at TEXT")

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_refresh_tokens_username
    ON refresh_tokens (username)
    """)

    # 🧠 PERSONAL API KEYS
    #
    # A key is shown to its owner exactly once. Only a keyed HMAC of the
    # key is stored, never the plaintext, so a copied database cannot be
    # used to call the service. `prefix` is the safe part shown in the
    # account list (enough to tell two keys apart, not enough to use).
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        key_hash TEXT NOT NULL UNIQUE,
        prefix TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        last_used_at TEXT,
        revoked INTEGER NOT NULL DEFAULT 0,
        revoked_at TEXT
    )
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_api_keys_username
    ON api_keys (username, revoked)
    """)

    # 🧠 MEMORY TABLE
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS memory (
        username TEXT,
        key TEXT,
        value TEXT
    )
    """)

    # 🧠 CONVERSATION HISTORY TABLE
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        role TEXT NOT NULL,
        message TEXT NOT NULL,
        meta_json TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)

    # Slice 2: messages belong to a named thread. The column is nullable at
    # the database level so old databases can be upgraded in place; the
    # backfill below assigns every pre-existing message to one legacy thread.
    cursor.execute("PRAGMA table_info(conversations)")
    conversation_columns = [row[1] for row in cursor.fetchall()]
    if "conversation_id" not in conversation_columns:
        cursor.execute("ALTER TABLE conversations ADD COLUMN conversation_id INTEGER")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS conversation_threads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT 'New chat',
        is_legacy INTEGER NOT NULL DEFAULT 0,
        pinned INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_conversations_username
    ON conversations (username, id)
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_conversations_thread
    ON conversations (username, conversation_id, id)
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_conversation_threads_user
    ON conversation_threads (username, updated_at, id)
    """)

    # Backfill old flat histories exactly once. No foreign key to users is
    # added deliberately: direct Brain callers and tests can use arbitrary
    # user IDs, and account deletion explicitly removes both tables.
    cursor.execute(
        "SELECT DISTINCT username FROM conversations WHERE conversation_id IS NULL"
    )
    legacy_users = [row[0] for row in cursor.fetchall()]
    for username in legacy_users:
        cursor.execute(
            """
            SELECT id FROM conversation_threads
            WHERE username = ? AND is_legacy = 1
            ORDER BY id LIMIT 1
            """,
            (username,),
        )
        legacy = cursor.fetchone()
        if legacy:
            legacy_id = legacy[0]
        else:
            cursor.execute(
                """
                SELECT MIN(created_at), MAX(created_at)
                FROM conversations
                WHERE username = ? AND conversation_id IS NULL
                """,
                (username,),
            )
            first_at, last_at = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO conversation_threads
                    (username, title, is_legacy, created_at, updated_at)
                VALUES (?, 'Conversation', 1, COALESCE(?, datetime('now')),
                        COALESCE(?, datetime('now')))
                """,
                (username, first_at, last_at),
            )
            legacy_id = cursor.lastrowid
        cursor.execute(
            """
            UPDATE conversations SET conversation_id = ?
            WHERE username = ? AND conversation_id IS NULL
            """,
            (legacy_id, username),
        )

    # 🧠 MESSAGE USAGE TABLE (daily chat quota)
    #
    # One row per (UTC date, username). Cybertob runs on a single GPU with
    # one sequential queue, so per-user and instance-wide daily caps keep
    # one heavy account from consuming the machine all day. The primary
    # key starts with usage_date, so the global SUM for a day is cheap.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS message_usage (
        usage_date TEXT NOT NULL,
        username TEXT NOT NULL,
        count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (usage_date, username)
    )
    """)

    # 🧠 OPT-IN ANSWER FEEDBACK
    # One row per assistant message and user. It is quality feedback only,
    # never training data. The note is optional and can be deleted by the user.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS message_feedback (
        message_id INTEGER PRIMARY KEY,
        username TEXT NOT NULL,
        rating INTEGER NOT NULL CHECK (rating IN (-1, 1)),
        note TEXT NOT NULL DEFAULT '',
        consent INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_message_feedback_username
    ON message_feedback (username, updated_at)
    """)

    # 🧠 LOGIN ATTEMPTS TABLE (account lockout)
    #
    # Tracks failed logins per username so an account can be temporarily
    # locked after repeated wrong passwords, independent of the per-IP
    # rate limit on the /login route. This stops a botnet spreading
    # guesses across many IP addresses from still cracking one account.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS login_attempts (
        username TEXT NOT NULL,
        ip TEXT NOT NULL DEFAULT '',
        failed_count INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        PRIMARY KEY (username, ip)
    )
    """)

    # Migration from the old schema (username PRIMARY KEY, no ip). A
    # single attacker must not be able to lock an account for everyone,
    # so failures are now scoped to (username, ip). Existing counters are
    # preserved as account-wide rows with an empty IP.
    cursor.execute("PRAGMA table_info(login_attempts)")
    login_columns = [row[1] for row in cursor.fetchall()]
    if "ip" not in login_columns:
        cursor.execute("ALTER TABLE login_attempts RENAME TO login_attempts_legacy")
        cursor.execute("""
        CREATE TABLE login_attempts (
            username TEXT NOT NULL,
            ip TEXT NOT NULL DEFAULT '',
            failed_count INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            PRIMARY KEY (username, ip)
        )
        """)
        cursor.execute("""
        INSERT OR IGNORE INTO login_attempts (username, ip, failed_count, locked_until)
        SELECT username, '', failed_count, locked_until FROM login_attempts_legacy
        """)
        cursor.execute("DROP TABLE login_attempts_legacy")

    # 🧠 UPLOADS TABLE (file upload tracking)
    #
    # Stores metadata about every uploaded file. The actual file bytes
    # live on disk under UPLOAD_DIR/<username>/<stored_filename>; this
    # table is what lets us enforce "only the owner can access their
    # own files" and lets a user list/delete what they've uploaded.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS uploads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        original_filename TEXT NOT NULL,
        stored_filename TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_uploads_username
    ON uploads (username)
    """)

    # 🧠 SEARCH CACHE TABLE — shared across ALL users. If one user's
    # message triggers a web search, results are cached by normalized
    # query text so anyone else asking the same thing gets an instant
    # cached answer instead of a fresh API call.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS search_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_normalized TEXT NOT NULL UNIQUE,
        results_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)

    # 🧠 SEARCH USAGE TABLE — one row per calendar date, counting real
    # SearXNG searches that day (cache hits don't count). Protects the
    # instance from being overloaded by a burst of activity.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS search_usage (
        date TEXT PRIMARY KEY,
        count INTEGER NOT NULL DEFAULT 0
    )
    """)

    # 🧠 KNOWLEDGE BASE TABLE — permanent storage of synthesized answers
    # from web searches. When a search produces a good answer, we save
    # the synthesized response so future users asking the same/similar
    # question get an instant answer without a fresh API call.
    # Keyed by normalized query (like search_cache), but stores the
    # FINAL answer text, not raw search results. Never expires.
    # NEW: Added verification_status and confidence_score for fact-checking.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS knowledge_base (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_normalized TEXT NOT NULL UNIQUE,
        answer_text TEXT NOT NULL,
        source_urls TEXT NOT NULL,  -- JSON array of source URLs
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        hit_count INTEGER NOT NULL DEFAULT 0,
        verification_status TEXT NOT NULL DEFAULT 'unverified',
        confidence_score REAL NOT NULL DEFAULT 0.0
    )
    """)

    # 🧠 FILE CONTENTS TABLE (lets Cybertob actually read uploads)
    #
    # Text extracted from an uploaded file (PDF, Word doc, plain text)
    # gets stored here once, at upload time, rather than re-extracting
    # it every time a question references the file. extraction_status
    # tells us WHY there's no text if extraction didn't work — e.g.
    # "unsupported" for images (no OCR/vision yet), "failed" for a
    # corrupt file, "empty" for a genuinely blank document.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS file_contents (
        upload_id INTEGER PRIMARY KEY,
        extracted_text TEXT,
        extraction_status TEXT NOT NULL DEFAULT 'pending',
        FOREIGN KEY (upload_id) REFERENCES uploads(id)
    )
    """)

    # 🧠 VERIFICATION RESULTS TABLE
    #
    # Stores cross-source verification results for factual claims.
    # Each verification attempt records:
    # - query_normalized: the normalized question/claim being verified
    # - claim_text: the specific factual claim extracted from the answer
    # - source_count: how many independent sources were checked
    # - agreeing_sources: how many sources agree with the claim
    # - conflicting_sources: how many sources contradict the claim
    # - confidence_score: 0.0-1.0 confidence based on source agreement
    # - verification_status: 'verified' | 'conflicted' | 'insufficient_sources' | 'unverifiable'
    # - sources_json: JSON array of {url, title, snippet, agrees: bool} for transparency
    # - created_at: timestamp
    # This lets us show users exactly WHY we're confident (or not) in an answer.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS verification_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_normalized TEXT NOT NULL,
        claim_text TEXT NOT NULL,
        source_count INTEGER NOT NULL DEFAULT 0,
        agreeing_sources INTEGER NOT NULL DEFAULT 0,
        conflicting_sources INTEGER NOT NULL DEFAULT 0,
        confidence_score REAL NOT NULL DEFAULT 0.0,
        verification_status TEXT NOT NULL DEFAULT 'unverifiable',
        sources_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_verification_query
    ON verification_results (query_normalized)
    """)

    # 🧠 AUDIT LOG TABLE
    #
    # Immutable, append-only log of all security-relevant events.
    # - event_type: structured type like "auth.login.success", "token.refresh.reuse_detected"
    # - username: actor (NULL for anonymous/unauthenticated actions)
    # - ip_address: client IP (redacted in log files via logger filter)
    # - outcome: "success", "failure", "blocked", "reuse_detected"
    # - details: JSON with event-specific data
    # - created_at: UTC timestamp
    # - prev_hash: SHA-256 hash of the previous audit log entry (hash chain for tamper evidence)
    # Indexed by (username, created_at) and (event_type, created_at) for fast queries.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        username TEXT,
        ip_address TEXT,
        outcome TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        prev_hash TEXT
    )
    """)

    # Migration: Add prev_hash column to existing audit_log table
    cursor.execute("PRAGMA table_info(audit_log)")
    columns = [row[1] for row in cursor.fetchall()]
    if "prev_hash" not in columns:
        cursor.execute("ALTER TABLE audit_log ADD COLUMN prev_hash TEXT")

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_audit_log_username_time
    ON audit_log (username, created_at DESC)
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_audit_log_event_type_time
    ON audit_log (event_type, created_at DESC)
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_audit_log_created_at
    ON audit_log (created_at DESC)
    """)

    # 🧠 ONE-TIME INVITE CODES
    #
    # Only a keyed HMAC of the code is stored, never the code itself. A
    # code can be used once, revoked, and expires; the plaintext is shown
    # to the owner exactly once by scripts/create_invite.py.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS invite_codes (
        code_hash TEXT PRIMARY KEY,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        expires_at TEXT,
        used_at TEXT,
        used_by TEXT,
        note TEXT NOT NULL DEFAULT '',
        revoked INTEGER NOT NULL DEFAULT 0
    )
    """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_invite_codes_used
    ON invite_codes (used_at)
    """)

    # 🧠 AUDIT RETENTION CHECKPOINT
    #
    # When old audit rows are pruned, the hash of the last deleted row is
    # kept here so the remaining hash chain still verifies. Single-row
    # table: id is always 1. An empty last_pruned_hash means the deleted
    # anchor was a legacy row with no hash (pre-chain), so verification
    # starts from None.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS audit_retention_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        last_pruned_id INTEGER NOT NULL,
        last_pruned_hash TEXT NOT NULL DEFAULT '',
        pruned_at TEXT NOT NULL
    )
    """)

    # Slice 3/4 additions (account roles, answer metadata). Idempotent, and
    # runs after the base tables so old and new databases converge.
    from backend.core.schema_extensions import apply_schema_extensions

    apply_schema_extensions(conn)

    conn.commit()
    conn.close()
