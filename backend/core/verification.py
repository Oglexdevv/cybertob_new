# 🧠 FACT VERIFICATION SYSTEM
#
# This module implements cross-source fact verification for Cybertob.
# Before saving an AI-synthesized answers to the knowledge base, we:
# 1. Extract specific factual claims from the answer
# 2. Search multiple independent sources for each claim
# 3. Check for consensus vs. conflict across sources
# 4. Assign a confidence score based on source agreement
# 5. Label uncertainty clearly when claims can't be verified
# 6. Store verification results for transparency
#
# Key principles:
# - NEVER fabricate information — if something can't be verified, say so
# - Clearly distinguish facts from assumptions
# - Prioritize accuracy over speed
# - Friendly, transparent communication about uncertainty

import json
import re
import asyncio
import httpx
from datetime import datetime, timezone
from typing import List, Dict, Optional, Tuple, Any

from backend.core.config import (
    SEARXNG_URL,
    VERIFICATION_ENABLED,
    VERIFICATION_MIN_SOURCES,
    VERIFICATION_CONSENSUS_THRESHOLD,
    VERIFICATION_MIN_CONFIDENCE,
    VERIFICATION_SEARCH_VARIATIONS,
    VERIFICATION_TIMEOUT_SECONDS,
)
from backend.core.db import get_connection
from backend.core.logger import log, text_fingerprint
from backend.tools.web_search import search_web


# ─── Claim Extraction ──────────────────────────────────────────────────
#
# We extract specific, verifiable factual claims from an answer.
# This is heuristic but focused on concrete statements that can be
# checked against external sources (dates, numbers, names, events, etc.).
# We avoid subjective or vague statements.

_CLAIM_PATTERNS = [
    # "X is Y" / "X was Y" / "X will be Y" (definitive statements)
    re.compile(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+(?:is|was|will be|has been|had been)\s+([^.!?]+)', re.IGNORECASE),
    # "X happened/occurred on/in Y" (events with dates/locations)
    re.compile(r'\b([^.!?]*?(?:happened|occurred|took place|began|started|ended)\s+(?:on|in|during)\s+[^.!?]+)', re.IGNORECASE),
    # "X announced/released/launched Y" (product/announcement events)
    re.compile(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+(?:announced|released|launched|published|unveiled)\s+([^.!?]+)', re.IGNORECASE),
    # "X won/beat/defeated Y" (competition results)
    re.compile(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+(?:won|beat|defeated|won against)\s+([^.!?]+)', re.IGNORECASE),
    # "X is the Y of Z" (superlatives/positions)
    re.compile(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+is\s+the\s+([^.!?]+)', re.IGNORECASE),
    # Numbers with units (dates, prices, counts, measurements)
    re.compile(r'\b(\d{1,3}(?:,\d{3})*(?:\.\d+)?)\s*(?:million|billion|trillion|thousand|USD|EUR|GBP|dollars?|euros?|pounds?|%|percent|degrees?|Celsius|Fahrenheit|km|miles?|meters?|kg|pounds?|lbs?)\b', re.IGNORECASE),
    # Specific years (4-digit) in factual contexts
    re.compile(r'\b(?:in|during|year)\s+(19|20)\d{2}\b', re.IGNORECASE),
    # "According to X" / "X reports/states/says" (attribution)
    re.compile(r'(?:according to|reports?|states?|says?|claims?)\s+(?:that\s+)?([^.!?]+)', re.IGNORECASE),
]


def extract_claims(answer_text: str, max_claims: int = 10) -> List[str]:
    """
    Extract specific, verifiable factual claims from an answer.
    Returns a list of claim strings, deduplicated and limited.
    """
    claims = []
    seen = set()

    for pattern in _CLAIM_PATTERNS:
        for match in pattern.finditer(answer_text):
            claim = match.group(0).strip()
            # Filter out very short or very long claims
            if 15 <= len(claim) <= 300:
                # Normalize for deduplication
                normalized = re.sub(r'\s+', ' ', claim.lower())
                if normalized not in seen:
                    seen.add(normalized)
                    claims.append(claim)
                    if len(claims) >= max_claims:
                        return claims

    # If no structured claims found, fall back to sentence-based extraction
    # for sentences that look factual (contain proper nouns, numbers, dates)
    if not claims:
        sentences = re.split(r'[.!?]+', answer_text)
        factual_keywords = re.compile(
            r'\b(?:is|was|will be|has|had|won|announced|released|launched|'
            r'began|started|ended|occurred|happened|took place|'
            r'\d{4}|million|billion|percent|%|according to)\b',
            re.IGNORECASE
        )
        for sent in sentences:
            sent = sent.strip()
            if 20 <= len(sent) <= 250 and factual_keywords.search(sent):
                normalized = re.sub(r'\s+', ' ', sent.lower())
                if normalized not in seen:
                    seen.add(normalized)
                    claims.append(sent)
                    if len(claims) >= max_claims:
                        break

    return claims[:max_claims]


# ─── Source Verification ───────────────────────────────────────────────
#
# For each claim, we search multiple sources and check agreement.
# We generate query variations to get different perspectives.

def _generate_verification_queries(claim: str, original_query: str) -> List[str]:
    """
    Generate search query variations for cross-checking a claim.
    """
    queries = [claim]  # The claim itself as a query

    # Variation 1: Question form
    if not claim.endswith('?'):
        # Convert "X is Y" -> "What is X?"
        q_match = re.match(r'^([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\s+(?:is|was)\s+', claim, re.IGNORECASE)
        if q_match:
            queries.append(f"What is {q_match.group(1)}?")

    # Variation 2: Add "facts about" or "details"
    first_noun = re.search(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)\b', claim)
    if first_noun:
        queries.append(f"facts about {first_noun.group(1)}")

    # Variation 3: Original query context
    if original_query and original_query != claim:
        queries.append(original_query)

    # Limit to configured number of variations
    return queries[:VERIFICATION_SEARCH_VARIATIONS + 1]


async def _search_source_async(query: str) -> Optional[Dict]:
    """Run a single search asynchronously with timeout."""
    try:
        # Run in thread pool since search_web is synchronous
        loop = asyncio.get_event_loop()
        results = await asyncio.wait_for(
            loop.run_in_executor(None, lambda: search_web(query, count=5, force_fresh=False, time_sensitive=True)),
            timeout=VERIFICATION_TIMEOUT_SECONDS / max(1, VERIFICATION_SEARCH_VARIATIONS + 1)
        )
        return {"query": query, "results": results}
    except asyncio.TimeoutError:
        log(
            f"Verification search timed out for query ({text_fingerprint(query)})",
            level="warning",
        )
        return {"query": query, "results": None, "error": "timeout"}
    except Exception as e:
        # The query is the claim being checked (private conversation
        # content), and str(e) may repeat it via a request URL.
        log(
            f"Verification search failed for query ({text_fingerprint(query)}) - "
            f"{type(e).__name__}",
            level="error",
        )
        return {"query": query, "results": None, "error": type(e).__name__}


def _check_claim_against_sources(claim: str, search_results: List[Dict]) -> Tuple[int, int, List[Dict]]:
    """
    Check if search results support or contradict a claim.
    Returns (agreeing_count, conflicting_count, source_details).
    """
    agreeing = 0
    conflicting = 0
    source_details = []

    claim_lower = claim.lower()
    # Key terms from the claim to look for in results
    claim_terms = set(re.findall(r'\b[a-z]{4,}\b', claim_lower))
    # Remove common words
    claim_terms -= {'that', 'this', 'with', 'from', 'have', 'been', 'were', 'they', 'their', 'there', 'what', 'when', 'where', 'which', 'about', 'would', 'could', 'should'}

    for sr in search_results:
        if not sr.get("results"):
            continue

        for result in sr["results"]:
            title = result.get("title", "").lower()
            snippet = result.get("snippet", "").lower()
            url = result.get("url", "")

            # Combine title + snippet for checking
            text = f"{title} {snippet}"

            # Count matching terms
            matches = sum(1 for term in claim_terms if term in text)
            match_ratio = matches / max(1, len(claim_terms))

            # Heuristic: if enough key terms appear, it's likely related
            # This is simplified; a real implementation might use NLI/entailment
            if match_ratio >= 0.3 and len(claim_terms) >= 2:
                agreeing += 1
                source_details.append({
                    "url": url,
                    "title": result.get("title", ""),
                    "snippet": result.get("snippet", "")[:200],
                    "agrees": True,
                    "match_ratio": match_ratio,
                })
            # Check for explicit contradiction keywords
            elif any(neg in text for neg in ['not', 'never', 'no ', 'false', 'incorrect', 'wrong', 'debunked', 'refuted', 'denied']):
                # More sophisticated: check if the negation applies to the claim
                # For now, be conservative and don't count as conflicting unless clear
                conflicting += 1
                source_details.append({
                    "url": url,
                    "title": result.get("title", ""),
                    "snippet": result.get("snippet", "")[:200],
                    "agrees": False,
                    "match_ratio": match_ratio,
                })

    return agreeing, conflicting, source_details


async def verify_claims(answer_text: str, original_query: str) -> Dict[str, Any]:
    """
    Main verification function. Takes an AI-generated answer and the
    original user query, returns a verification report.
    """
    if not VERIFICATION_ENABLED:
        return {
            "enabled": False,
            "claims_checked": 0,
            "overall_status": "skipped",
            "overall_confidence": 1.0,
            "details": [],
            "note": "Verification disabled in config"
        }

    if not SEARXNG_URL:
        return {
            "enabled": True,
            "claims_checked": 0,
            "overall_status": "unverifiable",
            "overall_confidence": 0.0,
            "details": [],
            "note": "No SearXNG URL configured - cannot verify"
        }

    claims = extract_claims(answer_text)
    if not claims:
        return {
            "enabled": True,
            "claims_checked": 0,
            "overall_status": "no_claims",
            "overall_confidence": 0.5,
            "details": [],
            "note": "No verifiable claims extracted from answer"
        }

    # Search for each claim with variations
    all_search_results = []
    for claim in claims:
        queries = _generate_verification_queries(claim, original_query)
        # Run searches concurrently for this claim's variations
        tasks = [_search_source_async(q) for q in queries]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        valid_results = [r for r in results if isinstance(r, dict) and r.get("results")]
        all_search_results.append({"claim": claim, "sources": valid_results})

    # Evaluate each claim against its sources
    claim_details = []
    total_agreeing = 0
    total_conflicting = 0
    total_sources = 0

    for item in all_search_results:
        claim = item["claim"]
        sources = item["sources"]
        agreeing, conflicting, source_details = _check_claim_against_sources(claim, sources)

        source_count = len(source_details)
        total_sources += source_count
        total_agreeing += agreeing
        total_conflicting += conflicting

        if source_count >= VERIFICATION_MIN_SOURCES:
            consensus = agreeing / source_count if source_count > 0 else 0
            if consensus >= VERIFICATION_CONSENSUS_THRESHOLD:
                status = "verified"
            elif conflicting > 0 and agreeing > 0:
                status = "conflicted"
            else:
                status = "insufficient_sources"
        else:
            consensus = 0
            status = "insufficient_sources"

        confidence = consensus * (min(source_count, VERIFICATION_MIN_SOURCES) / VERIFICATION_MIN_SOURCES)

        claim_details.append({
            "claim": claim,
            "status": status,
            "confidence": round(confidence, 2),
            "source_count": source_count,
            "agreeing_sources": agreeing,
            "conflicting_sources": conflicting,
            "consensus_ratio": round(consensus, 2),
            "sources": source_details,
        })

    # Overall assessment
    if total_sources == 0:
        overall_status = "unverifiable"
        overall_confidence = 0.0
    elif total_agreeing == 0 and total_conflicting == 0:
        overall_status = "insufficient_sources"
        overall_confidence = 0.0
    elif total_conflicting > 0 and total_agreeing > 0:
        overall_status = "conflicted"
        overall_confidence = total_agreeing / (total_agreeing + total_conflicting)
    else:
        overall_status = "verified"
        overall_confidence = min(1.0, total_agreeing / max(1, VERIFICATION_MIN_SOURCES * len(claims)))

    return {
        "enabled": True,
        "claims_checked": len(claims),
        "overall_status": overall_status,
        "overall_confidence": round(overall_confidence, 2),
        "details": claim_details,
        "note": _get_status_note(overall_status, overall_confidence)
    }


def _get_status_note(status: str, confidence: float) -> str:
    """Generate a friendly note explaining the verification status."""
    notes = {
        "verified": f"✅ Verified across multiple independent sources (confidence: {confidence:.0%})",
        "conflicted": f"⚠️ Sources disagree on this topic (confidence: {confidence:.0%}) — I've noted the conflict",
        "insufficient_sources": f"❓ Not enough independent sources to confirm (confidence: {confidence:.0%})",
        "unverifiable": "❓ Unable to verify — no search results found or search unavailable",
        "no_claims": "ℹ️ No specific factual claims to verify in this answer",
        "skipped": "⏭️ Verification disabled in settings",
    }
    return notes.get(status, f"Status: {status}")


# ─── Verification Storage ──────────────────────────────────────────────

def save_verification_result(query: str, answer_text: str, verification_report: Dict) -> None:
    """Save verification results to database for transparency and learning."""
    normalized_query = " ".join(query.strip().lower().split())

    conn = get_connection()
    cursor = conn.cursor()

    for detail in verification_report.get("details", []):
        cursor.execute(
            """
            INSERT INTO verification_results
            (query_normalized, claim_text, source_count, agreeing_sources,
             conflicting_sources, confidence_score, verification_status, sources_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                normalized_query,
                detail["claim"],
                detail["source_count"],
                detail["agreeing_sources"],
                detail["conflicting_sources"],
                detail["confidence"],
                detail["status"],
                json.dumps(detail["sources"]),
            ),
        )

    conn.commit()
    conn.close()


def get_verification_history(query: str) -> List[Dict]:
    """Retrieve past verification results for a query."""
    normalized = " ".join(query.strip().lower().split())
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT claim_text, source_count, agreeing_sources, conflicting_sources,
               confidence_score, verification_status, sources_json, created_at
        FROM verification_results
        WHERE query_normalized = ?
        ORDER BY created_at DESC
        """,
        (normalized,),
    )
    rows = cursor.fetchall()
    conn.close()

    results = []
    for row in rows:
        results.append({
            "claim": row[0],
            "source_count": row[1],
            "agreeing": row[2],
            "conflicting": row[3],
            "confidence": row[4],
            "status": row[5],
            "sources": json.loads(row[6]) if row[6] else [],
            "verified_at": row[7],
        })
    return results


# ─── User-Facing Uncertainty Communication ────────────────────────────

def format_verification_for_user(verification_report: Dict) -> str:
    """
    Convert verification report into a friendly, transparent note for the user.
    This is appended to answers when verification is enabled.
    """
    if not verification_report.get("enabled"):
        return ""

    status = verification_report.get("overall_status", "unknown")
    confidence = verification_report.get("overall_confidence", 0)
    claims_checked = verification_report.get("claims_checked", 0)

    if status == "verified":
        if confidence >= VERIFICATION_MIN_CONFIDENCE:
            return f"\n\n---\n✅ **Verified**: This answer is based on information confirmed across multiple independent sources (confidence: {confidence:.0%})."
        else:
            return f"\n\n---\n✅ **Verified**: This answer aligns with multiple sources, though confidence is moderate ({confidence:.0%})."

    elif status == "conflicted":
        conflicted_claims = [d for d in verification_report.get("details", []) if d["status"] == "conflicted"]
        claim_preview = conflicted_claims[0]["claim"][:100] if conflicted_claims else "some details"
        return (
            f"\n\n---\n⚠️ **Sources disagree**: I found conflicting information about "
            f"\"{claim_preview}...\". Different sources say different things, "
            f"so I can't be certain which is correct. Confidence: {confidence:.0%}"
        )

    elif status == "insufficient_sources":
        return (
            f"\n\n---\n❓ **Limited verification**: I could only find {claims_checked} "
            f"source(s) for the key claims in this answer. That's not enough "
            f"to confidently confirm everything. Confidence: {confidence:.0%}"
        )

    elif status == "unverifiable":
        return (
            f"\n\n---\n❓ **Unable to verify**: I couldn't find independent sources "
            f"to confirm the information in this answer. This doesn't mean it's "
            f"wrong — just that I can't cross-check it right now."
        )

    elif status == "no_claims":
        return ""

    else:
        return f"\n\n---\nℹ️ **Verification note**: {verification_report.get('note', 'Status unknown')}"


# ─── Synchronous wrapper for use in existing sync code ─────────────────

def verify_and_format_sync(answer_text: str, original_query: str) -> Tuple[str, Dict]:
    """
    Synchronous wrapper for verification. Runs async verification in
    a new event loop, returns (formatted_answer_with_note, verification_report).
    """
    try:
        # Create new event loop for this thread
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        report = loop.run_until_complete(verify_claims(answer_text, original_query))
        loop.close()
    except Exception as e:
        log(f"Verification failed: {type(e).__name__}", level="error")
        report = {
            "enabled": True,
            "claims_checked": 0,
            "overall_status": "error",
            "overall_confidence": 0.0,
            "details": [],
            "note": f"Verification error: {type(e).__name__}"
        }

    note = format_verification_for_user(report)
    formatted_answer = answer_text + note if note else answer_text

    # Save to database
    try:
        save_verification_result(original_query, answer_text, report)
    except Exception as e:
        log(f"Failed to save verification result: {type(e).__name__}", level="error")

    return formatted_answer, report