"""Keep runtime dependencies pinned and hash-locked.

An unpinned requirement silently follows whatever PyPI serves on the next
install. A pinned version without hashes still trusts the index to serve
the same bytes. The lock file pins every transitive dependency and records
a SHA-256 for each distribution, and CI installs it with
`pip install --require-hashes`. That is how a broken or swapped release is
stopped before it reaches a service that holds conversations and files.

`backend/requirements.txt` stays the human-readable direct list.
Regenerate the lock after any dependency change with:

    pip-compile --generate-hashes --output-file=backend/requirements.lock \
        backend/requirements.txt

The uvloop line carries a Windows marker because the lock is generated on
the live Windows machine but CI runs on Linux.
"""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
LOCK = ROOT / "backend" / "requirements.lock"


def _direct_requirements() -> list[str]:
    lines = REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    requirements = [
        line.strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert requirements, "backend/requirements.txt has no requirements"
    return requirements


def test_every_runtime_requirement_is_pinned():
    unpinned = [req for req in _direct_requirements() if "==" not in req]
    assert not unpinned, (
        "Every runtime requirement must pin an exact version with '=='. "
        f"Unpinned: {unpinned}"
    )


def test_hash_lock_exists_and_records_hashes():
    assert LOCK.exists(), "backend/requirements.lock is missing"
    text = LOCK.read_text(encoding="utf-8")

    hash_count = text.count("--hash=sha256:")
    assert hash_count >= 100, (
        "The lock file does not look hash-complete: only "
        f"{hash_count} SHA-256 hashes found"
    )


def test_lock_covers_every_direct_requirement():
    text = LOCK.read_text(encoding="utf-8")
    missing = []
    for requirement in _direct_requirements():
        name = re.split(r"[=<\s]", requirement, maxsplit=1)[0]
        name = name.split("[", 1)[0]
        pattern = re.compile(
            rf"^{re.escape(name)}(\[|==)", re.IGNORECASE | re.MULTILINE
        )
        if not pattern.search(text):
            missing.append(name)
    assert not missing, f"Direct requirements missing from the hash lock: {missing}"


def test_linux_only_uvloop_is_marked_for_linux():
    """The lock is generated on Windows, where uvloop is not installable.

    ChromaDB requires uvicorn[standard], whose Linux extra is uvloop. The
    line must carry a non-Windows marker or the Ubuntu CI install fails.
    """
    text = LOCK.read_text(encoding="utf-8")
    match = re.search(r"^uvloop==[^\n]+(?:\n[ \t]+--hash[^\n]+)*", text, re.MULTILINE)
    assert match, "uvloop is missing from the lock"
    assert 'sys_platform != "win32"' in match.group(0)
