"""Public Privacy Policy and Terms of Service pages.

The source of truth stays in the repository-root Markdown files, so the
same text can be reviewed in a diff, printed, or handed to a lawyer. This
module only renders it. The files are trusted repository content, never
user input; the site's CSP still blocks inline scripts and styles.

The pages are intentionally public and cacheable: they contain no session
data and must be readable before someone creates an account.
"""

import re
from functools import lru_cache
from pathlib import Path

import markdown
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def _asset_version() -> str:
    """Read the cache-bust version from the page that actually uses it.

    One source of truth means a frontend version bump cannot leave
    /privacy and /terms pinned to an old stylesheet.
    """
    try:
        html = (_PROJECT_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    except OSError:
        return "1"
    match = re.search(r'/static/style\.css\?v=([^"&]+)', html)
    return match.group(1) if match else "1"


_STYLESHEET = f"/static/style.css?v={_asset_version()}"

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{title} - Cybertob</title>
<link rel="stylesheet" href="{stylesheet}" />
</head>
<body class="legal-body">
<main class="legal-page">
<nav class="legal-back"><a href="/">&larr; Back to Cybertob</a></nav>
{body}
</main>
</body>
</html>
"""


def _render(filename: str, title: str) -> HTMLResponse:
    source = (_PROJECT_ROOT / filename).read_text(encoding="utf-8")
    body = markdown.markdown(
        source,
        extensions=["tables", "sane_lists"],
    )
    page = _PAGE.format(
        title=title,
        stylesheet=_STYLESHEET,
        body=body,
    )
    return HTMLResponse(
        content=page,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/privacy", response_class=HTMLResponse)
def privacy_policy():
    """Render the Privacy Policy from PRIVACY_POLICY.md."""
    return _render("PRIVACY_POLICY.md", "Privacy Policy")


@router.get("/terms", response_class=HTMLResponse)
def terms_of_service():
    """Render the Terms of Service from TERMS_OF_SERVICE.md."""
    return _render("TERMS_OF_SERVICE.md", "Terms of Service")


@router.get("/about", response_class=HTMLResponse)
def about_cybertob():
    """Render the plain-language 'what it is and is not' page."""
    return _render("ABOUT.md", "What Cybertob is")
