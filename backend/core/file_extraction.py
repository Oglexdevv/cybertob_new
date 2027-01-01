# 🧠 FILE TEXT EXTRACTION
#
# Pulls plain text out of an uploaded file so Cybertob can actually
# answer questions about it, instead of just storing the file blindly.
# Runs once, right when a file is uploaded — not re-extracted every
# time someone asks about it.
#
# Supported today: .txt, .md (read directly), .pdf (pypdf), .docx
# (python-docx) — all pure-Python, free, fully local, no API calls.
# Images (.png/.jpg/.jpeg) are NOT supported yet — that needs either
# OCR or a vision-capable model call, which is a bigger future step
# (Ollama's gemma3 can actually do this — see notes in chat). For now,
# images upload and store fine, they just can't be asked about.
#
# ── Resource limits (Tier 1 hardening) ─────────────────────────────────
#
# A 10MB PDF can contain thousands of pages, and a malicious .docx can be
# a zip bomb (a few KB compressed expanding to gigabytes in memory). Both
# used to be handed straight to pypdf/python-docx with no ceiling, so one
# upload could occupy or exhaust the laptop that runs Cybertob.
#
# Limits now apply to every extraction:
#   MAX_EXTRACT_CHARS              total characters kept per file
#   MAX_EXTRACT_PDF_PAGES          PDF pages actually parsed
#   MAX_EXTRACT_DOCX_UNCOMPRESSED  total size of a .docx after unzipping
#
# When a document exceeds a limit we keep the part we already read and
# report "too_large" — the user can still ask about the beginning of the
# file, and the upload note explains that the rest was skipped. A zip
# bomb is rejected before parsing at all, with no text stored.

import zipfile

from pypdf import PdfReader
from docx import Document

from backend.core.config import (
    MAX_EXTRACT_CHARS,
    MAX_EXTRACT_PDF_PAGES,
    MAX_EXTRACT_DOCX_UNCOMPRESSED_MB,
)
from backend.core.logger import log


class _ExtractionTooLarge(Exception):
    """Raised when a document is rejected before parsing (zip bomb guard)."""


def extract_text(file_path: str, extension: str):
    """
    Returns (text_or_none, status).
    status is one of: "ok", "too_large", "unsupported", "empty", "failed".
    """
    ext = extension.lower()

    try:
        if ext in (".txt", ".md"):
            text, truncated = _extract_plain_text(file_path)
        elif ext == ".pdf":
            text, truncated = _extract_pdf(file_path)
        elif ext == ".docx":
            text, truncated = _extract_docx(file_path)
        else:
            # Images and anything else not explicitly handled above.
            return None, "unsupported"

        text = (text or "").strip()
        if not text:
            return None, "empty"
        if truncated:
            return text, "too_large"
        return text, "ok"

    except _ExtractionTooLarge:
        # Rejected before parsing — nothing safe to keep.
        log(f"File extraction refused (decompressed size limit): {file_path}", level="warning")
        return None, "too_large"
    except Exception as e:
        log(f"File text extraction failed: {type(e).__name__}", level="error")
        return None, "failed"


def _cap_text(text: str):
    """Trim to MAX_EXTRACT_CHARS, reporting whether anything was dropped."""
    if len(text) > MAX_EXTRACT_CHARS:
        return text[:MAX_EXTRACT_CHARS], True
    return text, False


def _extract_plain_text(file_path: str):
    # Read one character past the cap so we know whether to flag truncation,
    # without ever loading the whole (possibly huge) file.
    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read(MAX_EXTRACT_CHARS + 1)
    return _cap_text(text)


def _extract_pdf(file_path: str):
    reader = PdfReader(file_path)
    total_pages = len(reader.pages)
    truncated = total_pages > MAX_EXTRACT_PDF_PAGES

    parts = []
    size = 0
    for index, page in enumerate(reader.pages):
        if index >= MAX_EXTRACT_PDF_PAGES:
            break
        page_text = page.extract_text() or ""
        # Page markers let a later answer cite the page a passage came from.
        # They are plain text, so chunking and storage need no new schema.
        marker = f"[[page {index + 1}]]"
        parts.append(marker)
        parts.append(page_text)
        size += len(marker) + len(page_text) + 1
        if size > MAX_EXTRACT_CHARS:
            truncated = True
            break

    text, capped = _cap_text("\n".join(parts))
    return text, truncated or capped


def _check_docx_size(file_path: str) -> None:
    """Reject zip bombs before python-docx expands them into memory."""
    limit = MAX_EXTRACT_DOCX_UNCOMPRESSED_MB * 1024 * 1024
    total = 0
    with zipfile.ZipFile(file_path) as archive:
        for info in archive.infolist():
            total += max(info.file_size, 0)
            if total > limit:
                raise _ExtractionTooLarge()


def _extract_docx(file_path: str):
    _check_docx_size(file_path)

    doc = Document(file_path)

    parts = []
    size = 0
    truncated = False

    for paragraph in doc.paragraphs:
        parts.append(paragraph.text)
        size += len(paragraph.text) + 1
        if size > MAX_EXTRACT_CHARS:
            truncated = True
            break

    # Tables are often where the useful data lives in Word documents.
    if not truncated:
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
                    size += len(cell.text) + 1
                    if size > MAX_EXTRACT_CHARS:
                        truncated = True
                        break
                if truncated:
                    break
            if truncated:
                break

    text, capped = _cap_text("\n".join(parts))
    return text, truncated or capped
