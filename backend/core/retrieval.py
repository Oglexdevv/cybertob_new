"""Small, deterministic retrieval helpers shared by search, files and memory.

No model-specific prompt templates live here. Passages are plain text and the
question is placed after the context, which works with Ollama's own chat
template for whichever model is configured.
"""

import math
import re

from backend.core.config import (
    FILE_CHUNK_OVERLAP,
    FILE_CHUNK_SIZE,
    FILE_MAX_CHUNKS,
    MEMORY_FACT_LIMIT,
    SEARCH_PASSAGE_CHARS,
    SEARCH_RESULT_COUNT,
)

_WORD_RE = re.compile(r"[\w'-]+", re.UNICODE)
_STOP_WORDS = {
    "what", "when", "where", "which", "who", "why", "how", "does", "did",
    "the", "and", "for", "with", "from", "that", "this", "there", "their",
    "about", "into", "are", "was", "were", "you", "your", "yours", "can",
    "could", "please", "tell", "show", "give", "file", "document", "say",
}


def _terms(text: str) -> set:
    return {
        word.lower()
        for word in _WORD_RE.findall(text or "")
        if len(word) >= 3 and word.lower() not in _STOP_WORDS
    }


def chunk_text(text: str, chunk_size=None, overlap=None) -> list:
    """Split text into bounded, overlapping chunks without cutting mid-word."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    size = max(200, int(chunk_size or FILE_CHUNK_SIZE))
    overlap = max(0, min(int(overlap if overlap is not None else FILE_CHUNK_OVERLAP), size // 2))

    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            # Prefer a paragraph, newline or sentence boundary near the end.
            window = text[start:end]
            candidates = [
                window.rfind("\n\n"),
                window.rfind("\n"),
                window.rfind(". "),
                window.rfind(" "),
            ]
            boundary = max(candidates)
            if boundary >= size // 2:
                end = start + boundary + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def select_relevant_chunks(text: str, question: str, max_chunks=None) -> list:
    """Return at most max_chunks, ranked by simple lexical relevance.

    This is intentionally local and cheap. It avoids sending the first N
    characters of a large document when the answer is near the end.
    """
    limit = max(1, int(max_chunks or FILE_MAX_CHUNKS))
    chunks = chunk_text(text)
    if len(chunks) <= limit:
        return chunks
    return [entry["text"] for entry in _rank_entries(
        [{"text": chunk, "page": None} for chunk in chunks], question, limit
    )]


# PDF extraction writes `[[page 3]]` markers before each page's text. The
# marker survives chunking and lets an answer cite a real page instead of
# guessing. Files extracted before this feature simply have no markers.
_PAGE_MARKER_RE = re.compile(r"\[\[page\s+(\d+)\]\]", re.IGNORECASE)


def split_paged_text(text: str) -> list:
    """Split marked text into [(page_number_or_None, page_text), ...]."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    matches = list(_PAGE_MARKER_RE.finditer(text))
    if not matches:
        return [(None, text)]

    pages = []
    prefix = text[: matches[0].start()].strip()
    if prefix:
        pages.append((None, prefix))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        page_text = text[start:end].strip()
        if page_text:
            pages.append((int(match.group(1)), page_text))
    return pages


def select_relevant_chunks_with_pages(text: str, question: str, max_chunks=None) -> list:
    """Like select_relevant_chunks, but keep the source page for each chunk.

    Returns dictionaries: {"text": ..., "page": int-or-None}. Page numbers
    come only from the extraction markers, never from the model.
    """
    limit = max(1, int(max_chunks or FILE_MAX_CHUNKS))
    entries = []
    for page, page_text in split_paged_text(text):
        for chunk in chunk_text(page_text):
            entries.append({"text": chunk, "page": page})
    if len(entries) <= limit:
        return entries
    return _rank_entries(entries, question, limit)


def _rank_entries(entries: list, question: str, limit: int) -> list:
    """Rank {"text", "page"} entries, then restore document order.

    Scoring is a small, local BM25-style model: term frequency saturates
    (a passage that repeats a word once is almost as good as one that
    repeats it five times) and rare question terms are weighted more heavily
    than common ones. A coverage bonus keeps a passage that hits several
    distinct question terms above one that hits a single term many times.
    """
    terms = _terms(question)
    if not terms:
        return [item[2] for item in sorted(
            ((index, entry) for index, entry in enumerate(entries)),
            key=lambda item: item[0],
        )[:limit]]

    total = len(entries)
    # Inverse document frequency over this small corpus of chunks.
    idf = {}
    for term in terms:
        df = sum(
            1 for entry in entries
            if term in _WORD_RE.findall((entry["text"] or "").lower())
        )
        idf[term] = math.log((total + 1) / (df + 1)) + 1.0

    scored = []
    for index, entry in enumerate(entries):
        words = _WORD_RE.findall((entry["text"] or "").lower())
        if not words:
            score = 0.0
        else:
            # Term frequency with saturation (k1 = 1.5).
            tf_counts = {}
            for word in words:
                if word in terms:
                    tf_counts[word] = tf_counts.get(word, 0) + 1
            tf_score = 0.0
            for term, tf in tf_counts.items():
                tf_score += idf[term] * (tf * 2.5) / (tf + 1.5)
            # Coverage bonus: hitting several distinct question terms matters.
            coverage = len(terms.intersection(tf_counts))
            score = tf_score + 0.5 * coverage
        scored.append((score, index, entry))

    selected = sorted(scored, key=lambda item: (-item[0], item[1]))[:limit]
    # Keep the selected passages in document order for easier reading.
    return [item[2] for item in sorted(selected, key=lambda item: item[1])]



def trim_search_results(
    results: list,
    limit=None,
    passage_chars=None,
    question: str = "",
) -> list:
    """Keep a bounded, question-ranked set of short search passages.

    Search engines order by their own idea of relevance, which is not always
    the question's. When a question is supplied, passages whose title or
    snippet matches its terms are preferred; the selected passages are then
    restored to engine order so citations read naturally. Without a
    question the first N results are kept, which is what callers and tests
    did before ranking existed.
    """
    count = max(1, min(int(limit or SEARCH_RESULT_COUNT), 5))
    max_chars = max(100, int(passage_chars or SEARCH_PASSAGE_CHARS))
    cleaned = []
    for result in results or []:
        snippet = " ".join(str(result.get("snippet", "")).split())[:max_chars]
        cleaned.append(
            {
                "title": " ".join(str(result.get("title", "")).split())[:200],
                "url": str(result.get("url", "")),
                "snippet": snippet,
            }
        )

    if _terms(question) and len(cleaned) > count:
        entries = [
            {"text": f"{item['title']} {item['snippet']}", "page": index}
            for index, item in enumerate(cleaned)
        ]
        chosen = _rank_entries(entries, question, count)
        return [cleaned[entry["page"]] for entry in chosen]

    return cleaned[:count]


# Facts that identify the person rather than answer one question. They are
# always sent to the model: a cap of four "relevant" facts used to drop the
# user's own name whenever the question was about something else.
IDENTITY_KEYS = ("name", "location", "job", "language", "timezone")


def select_relevant_facts(facts: dict, question: str, limit=None) -> dict:
    """Keep the stable identity facts plus a few relevant ones.

    `limit` bounds only the non-identity facts, so a handful of favourites
    can never push out the name.
    """
    facts = dict(facts or {})
    if not facts:
        return {}
    count = max(1, int(limit or MEMORY_FACT_LIMIT))

    identity = {key: value for key, value in facts.items() if key in IDENTITY_KEYS}
    others = {key: value for key, value in facts.items() if key not in IDENTITY_KEYS}
    if len(others) <= count:
        identity.update(others)
        return identity

    terms = _terms(question)
    ranked = []
    for key, value in others.items():
        haystack = f"{key} {value}".lower()
        score = len(terms.intersection(_WORD_RE.findall(haystack)))
        # Direct questions about a named field should retain that field.
        if key.lower() in terms:
            score += 2
        ranked.append((score, key, value))
    chosen = sorted(ranked, key=lambda item: (-item[0], item[1]))[:count]
    identity.update({key: value for _score, key, value in chosen})
    return identity


def grounded_prompt(question: str, passages: list, source_label: str) -> str:
    """Plain model-neutral context with the question at the very end."""
    body = "\n\n".join(passage.strip() for passage in passages if passage.strip())
    return (
        f"Relevant {source_label} passages:\n\n{body}\n\n"
        "Use only the passages above. If they do not contain the answer, say so.\n\n"
        f"Question: {question.strip()}"
    )
