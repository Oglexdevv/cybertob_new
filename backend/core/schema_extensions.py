"""Small, idempotent schema additions applied after the base tables.

`init_db()` owns the table definitions. This module owns the columns that
were added later, so each migration is easy to find, safe to run on every
startup, and can never leave a half-changed table behind.

Adding a column here is not a substitute for adding it to the CREATE TABLE
in `db.py`: new databases get it from the schema, old databases get it
from this function. Both paths must agree.
"""

from backend.core.logger import log


def apply_schema_extensions(conn) -> None:
    """Add Slice 3/4 columns and make sure an administrator exists."""
    cursor = conn.cursor()

    # Slice 4: account roles. Existing databases predate the column; new
    # ones get it from db.py's CREATE TABLE users.
    cursor.execute("PRAGMA table_info(users)")
    user_columns = [row[1] for row in cursor.fetchall()]
    if "role" not in user_columns:
        cursor.execute(
            "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'"
        )
        log("Added role column to users")

    # Phase 1: an account may opt out of the shared answer caches. The
    # default is on because the owner chose to keep the shared knowledge
    # base while it is legal and filtered; the switch makes that a real
    # choice rather than a policy sentence.
    if "shared_cache_enabled" not in user_columns:
        cursor.execute(
            "ALTER TABLE users ADD COLUMN shared_cache_enabled "
            "INTEGER NOT NULL DEFAULT 1"
        )
        log("Added shared_cache_enabled column to users")

    # Phase 2C: a one-time welcome guide. The default here is deliberately
    # the opposite of db.py's CREATE TABLE default (0): an account that
    # existed before this column has already been using the product and
    # must not be greeted like a new arrival. create_user() writes 0
    # explicitly, so accounts created later still see the guide even on a
    # database that was upgraded through this migration.
    if "onboarding_seen" not in user_columns:
        cursor.execute(
            "ALTER TABLE users ADD COLUMN onboarding_seen "
            "INTEGER NOT NULL DEFAULT 1"
        )
        log("Added onboarding_seen column to users")

    # A toolbox with no admin cannot be administered. On the first start
    # after this upgrade, the oldest account (the owner who created the
    # instance) becomes the administrator. Later signups stay 'user'
    # unless an admin promotes them.
    cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            """
            UPDATE users SET role = 'admin'
            WHERE username = (
                SELECT username FROM users ORDER BY rowid ASC LIMIT 1
            )
            """
        )
        if cursor.rowcount:
            log("Promoted the oldest account to administrator")

    # Slice 3: provenance/follow-up metadata stored with an assistant
    # answer. It is a JSON blob so the shape can grow without another
    # migration for every small field.
    cursor.execute("PRAGMA table_info(conversations)")
    conversation_columns = [row[1] for row in cursor.fetchall()]
    if "meta_json" not in conversation_columns:
        cursor.execute("ALTER TABLE conversations ADD COLUMN meta_json TEXT")
        log("Added meta_json column to conversations")

    # Slice 5 (workspace): pin and archive flags on conversation threads.
    cursor.execute("PRAGMA table_info(conversation_threads)")
    thread_columns = [row[1] for row in cursor.fetchall()]
    if "pinned" not in thread_columns:
        cursor.execute(
            "ALTER TABLE conversation_threads ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
        )
        log("Added pinned column to conversation_threads")
    if "archived" not in thread_columns:
        cursor.execute(
            "ALTER TABLE conversation_threads ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
        )
        log("Added archived column to conversation_threads")

    conn.commit()
