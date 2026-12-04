"""Jinja2 setup shared by all routes. Every page extends base.html, which renders the banner."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.i18n import translator
from core import constants
from core.queue import SORT_DEFAULT_DIR, SORTS
from core.settings import get_settings
from core.status import diversion_dates

APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def _money(value) -> str:
    if value is None:
        return "—"
    return f"${value:,.2f}".replace(".00", "")


def _pct(value) -> str:
    return "—" if value is None else f"{value:.0%}"


def _asset_version() -> str:
    """A fingerprint of the stylesheet and script, added to their links, so browsers fetch the
    new files after a deploy instead of reusing an old cached copy."""
    digest = hashlib.sha256()
    for rel in ("static/css/app.css", "static/js/app.js"):
        digest.update((APP_DIR / rel).read_bytes())
    return digest.hexdigest()[:10]


templates.env.filters["money"] = _money
templates.env.filters["pct"] = _pct
templates.env.globals.update(
    BANNER_TEXT=constants.BANNER_TEXT,
    DISCLOSURE_TEXT=constants.DISCLOSURE_TEXT,
    STATUSES=constants.STATUSES,
    POTENTIALS=constants.POTENTIALS,
    PATHWAYS=constants.PATHWAYS,
    CONFIDENCES=(constants.HIGH, constants.MEDIUM, constants.LOW),
    SORTS=SORTS,
    SORT_DEFAULT_DIR=SORT_DEFAULT_DIR,
    diversion_dates=diversion_dates,
    ASSET_VERSION=_asset_version(),
)


def render(request: Request, name: str, *, status_code: int = 200, **context):
    lang = context.setdefault("lang", "en")
    context.setdefault("t", translator(lang))
    context.setdefault("user", getattr(request.state, "user", None))
    context.setdefault("demo_guide", get_settings().demo_guide_on_home)
    context.setdefault(
        "csrf_token", request.session.get("csrf") if "session" in request.scope else None
    )
    return templates.TemplateResponse(request, name, context, status_code=status_code)
