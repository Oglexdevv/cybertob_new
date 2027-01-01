# 🧠 PERMANENT KNOWLEDGE BASE
#
# This is the "if two users ask the same thing, the second gets the
# synthesized answer instantly" logic. Unlike search_cache (raw SearXNG
# results, expires in 24h), this stores the FINAL synthesized answer
# from the AI — the actual response a user received. It NEVER expires.
# Shared across ALL users so knowledge accumulates globally.
#
# NEW: Before saving, answers are cross-verified against multiple sources.
# Answers with low confidence or conflicts are flagged and NOT auto-saved.

import json
import sqlite3
import asyncio

from backend.core.config import DB_PATH, VERIFICATION_ENABLED, VERIFICATION_MIN_CONFIDENCE
from backend.core.db import get_connection
from backend.core.logger import log
from backend.core.shared_cache_policy import is_shareable_query
from backend.core.verification import verify_claims, format_verification_for_user, save_verification_result


def _normalize(query: str) -> str:
    return " ".join(query.strip().lower().split())


def get_knowledge_answer(query: str):
    """Returns stored answer dict if found, else None."""
    # Defence in depth: the caller already screens the question, but a
    # personal-looking query must never be answered from a shared cache
    # even if a future caller forgets the check.
    if not is_shareable_query(query):
        return None

    normalized = _normalize(query)
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT answer_text, source_urls, hit_count, verification_status, confidence_score FROM knowledge_base WHERE query_normalized = ?",
        (normalized,),
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        return None

    answer, source_urls_json, hit_count, verification_status, confidence_score = row
    return {
        "answer": answer,
        "source_urls": json.loads(source_urls_json) if source_urls_json else [],
        "hit_count": hit_count,
        "verification_status": verification_status,
        "confidence_score": confidence_score,
    }


def save_knowledge_answer(query: str, answer: str, source_urls: list):
    """
    Save or update a synthesized answer in the knowledge base.
    NEW: Runs verification first. Only saves if verified with sufficient confidence.
    Returns tuple (saved: bool, verification_report: dict).
    """
    # A personal question must not become a shared, long-lived row. The
    # person still gets their answer; it simply stays in their own thread.
    if not is_shareable_query(query):
        return False, {"skipped": "personal_query"}

    if VERIFICATION_ENABLED:
        # Run verification - handle both sync and async contexts
        try:
            try:
                loop = asyncio.get_running_loop()
                # Already in an async context - run in thread pool
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor() as executor:
                    future = executor.submit(asyncio.run, verify_claims(answer, query))
                    report = future.result(timeout=30)
            except RuntimeError:
                # No running loop - create one
                report = asyncio.run(verify_claims(answer, query))
        except Exception as e:
            log(f"Verification failed, skipping knowledge base save: {type(e).__name__}", level="error")
            return False, {"error": type(e).__name__}

        # Check if verified with sufficient confidence
        confidence = report.get("overall_confidence", 0.0)
        status = report.get("overall_status", "error")

        if status != "verified" or confidence < VERIFICATION_MIN_CONFIDENCE:
            # Don't auto-save - log and return verification info for manual review
            log(f"Knowledge base save skipped: verification status={status}, confidence={confidence:.2f} (min={VERIFICATION_MIN_CONFIDENCE})", level="warning")
            return False, report

        # Add verification note to answer for transparency
        verification_note = format_verification_for_user(report)
        if verification_note:
            answer = answer + verification_note

    # Save to knowledge base
    normalized = _normalize(query)
    source_urls_json = json.dumps(source_urls)

    # Extract verification metadata
    verification_status = report.get("overall_status", "unverified") if VERIFICATION_ENABLED else "unverified"
    confidence_score = report.get("overall_confidence", 0.0) if VERIFICATION_ENABLED else 0.0

    conn = get_connection()
    cursor = conn.cursor()

    # Check if exists - need to handle schema migration
    cursor.execute(
        "SELECT id FROM knowledge_base WHERE query_normalized = ?", (normalized,)
    )
    existing = cursor.fetchone()

    if existing:
        # Update: keep original created_at, increment hit_count, update answer
        cursor.execute(
            """
            UPDATE knowledge_base
            SET answer_text = ?, source_urls = ?, hit_count = hit_count + 1,
                verification_status = ?, confidence_score = ?
            WHERE query_normalized = ?
            """,
            (answer, source_urls_json, verification_status, confidence_score, normalized),
        )
    else:
        # Insert new
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        cursor.execute(
            """
            INSERT INTO knowledge_base (query_normalized, answer_text, source_urls, created_at, hit_count, verification_status, confidence_score)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            """,
            (normalized, answer, source_urls_json, now, verification_status, confidence_score),
        )

    conn.commit()
    conn.close()

    # Also save verification result for audit trail
    try:
        save_verification_result(query, answer, report)
    except Exception as e:
        log(f"Failed to save verification result: {type(e).__name__}", level="error")

    return True, report


def list_knowledge_entries(
    query: str = "",
    limit: int = 50,
    verified_only: bool = True,
    include_personal: bool = False,
) -> list:
    """Browse shared answers without exposing anything unverified.

    The user-facing browser sees only answers the fact-check marked
    "verified" at or above the configured confidence, and it hides rows
    whose question looks personal even if an older version stored one.
    An administrator sees every row so they can remove a bad one.
    """
    safe_limit = max(1, min(int(limit), 200))
    clean_query = " ".join((query or "").strip().lower().split())[:200]

    sql = """
        SELECT id, query_normalized, answer_text, source_urls, created_at,
               hit_count, verification_status, confidence_score
        FROM knowledge_base
        WHERE 1 = 1
    """
    params = []
    if verified_only:
        sql += """
          AND verification_status = 'verified'
          AND confidence_score >= ?
        """
        params.append(VERIFICATION_MIN_CONFIDENCE)
    if clean_query:
        sql += " AND instr(query_normalized, ?) > 0"
        params.append(clean_query)
    sql += " ORDER BY hit_count DESC, created_at DESC LIMIT ?"
    params.append(safe_limit)

    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    entries = []
    for row in rows:
        if not include_personal and not is_shareable_query(row[1]):
            continue
        try:
            urls = json.loads(row[3]) if row[3] else []
        except (TypeError, ValueError):
            urls = []
        entries.append(
            {
                "id": row[0],
                "question": row[1],
                "answer": row[2],
                "source_urls": urls,
                "created_at": row[4],
                "hit_count": row[5],
                "verification_status": row[6],
                "confidence": row[7],
            }
        )
    return entries


def count_knowledge_entries(
    verified_only: bool = True, include_personal: bool = False
) -> int:
    sql = "SELECT query_normalized, verification_status, confidence_score FROM knowledge_base"
    params = []
    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    total = 0
    for question, status, confidence in rows:
        if verified_only and (
            status != "verified" or (confidence or 0) < VERIFICATION_MIN_CONFIDENCE
        ):
            continue
        if not include_personal and not is_shareable_query(question):
            continue
        total += 1
    return total


def purge_knowledge_base() -> int:
    """Remove every shared answer. Only an administrator calls this."""
    conn = get_connection()
    try:
        cursor = conn.execute("DELETE FROM knowledge_base")
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def delete_knowledge_entry(entry_id: int) -> bool:
    """Remove one shared answer. Only an administrator calls this."""
    conn = get_connection()
    try:
        cursor = conn.execute("DELETE FROM knowledge_base WHERE id = ?", (entry_id,))
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


# Schema migration helper - call on startup if needed
def ensure_verification_columns():
    """Add verification columns to knowledge_base if they don't exist."""
    conn = get_connection()
    cursor = conn.cursor()

    # Check if columns exist
    cursor.execute("PRAGMA table_info(knowledge_base)")
    columns = [row[1] for row in cursor.fetchall()]

    if "verification_status" not in columns:
        cursor.execute("ALTER TABLE knowledge_base ADD COLUMN verification_status TEXT DEFAULT 'unverified'")
        log("Added verification_status column to knowledge_base")

    if "confidence_score" not in columns:
        cursor.execute("ALTER TABLE knowledge_base ADD COLUMN confidence_score REAL DEFAULT 0.0")
        log("Added confidence_score column to knowledge_base")

    conn.commit()
    conn.close()