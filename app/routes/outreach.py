"""Admin: Links & letters. Every case has a private link for each tenant and for the landlord
(core/parties.py). The admin finds the cases to contact (by default those marked "Needs
outreach"), opens a party's link to answer as them while testing, or prints letters with the QR
code for mailing. Printing is written to the audit log, and the page shows when each letter was
last printed so nobody is mailed twice by mistake.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import require_roles
from app.deps import get_db
from app.i18n import translator
from app.templating import render
from core.audit import log
from core.constants import ADMIN, LANDLORD, NEEDS_OUTREACH, TENANT
from core.models import AuditLog, Party, User
from core.queue import call_list, get_visible_case
from core.tokens import party_url, qr_png

router = APIRouter(prefix="/admin")
admin_only = require_roles(ADMIN)
SHOW = {"outreach": "Needs outreach, hearing ahead", "open": "All open cases"}
MAX_PRINT = 200  # letters in one print run


def _last_printed(db: Session) -> dict[int, datetime]:
    """Party id -> when its letter was last printed (from the audit log)."""
    printed: dict[int, datetime] = {}
    entries = db.execute(
        select(AuditLog.at, AuditLog.details).where(AuditLog.action == "print_letter")
    )
    for at, details in entries:
        party_id = (details or {}).get("party_id")
        if party_id and (party_id not in printed or at > printed[party_id]):
            printed[party_id] = at
    return printed


def mailing_lines(address: str | None) -> list[str]:
    """'84790 Baker Street, East Jeremyside, IN 46070' -> street line, then city, state and ZIP."""
    street, _, rest = (address or "").partition(",")
    return [line.strip() for line in (street, rest) if line.strip()]


def _visible_party(db: Session, party_id: int, user: User) -> Party:
    party = db.get(Party, party_id)
    if party is None or get_visible_case(db, party.case_id, user.role) is None:
        raise HTTPException(status_code=404, detail="Not found")
    return party


def _letter(party: Party) -> dict:
    case = party.case
    tenant = party.role == TENANT
    return {
        "party": party,
        "case": case,
        "url": party_url(party),
        "name": party.full_name or ("Tenant" if tenant else case.plaintiff.label),
        # The court export carries the tenant's mailing address only; landlords have none here.
        "address": mailing_lines(case.mailing_address) if tenant else [],
    }


@router.get("/letters")
def letters_page(
    request: Request,
    show: str = "outreach",
    court: str = "",
    q: str = "",
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    show = show if show in SHOW else "outreach"
    rows = call_list(
        db, user.role, pathway=NEEDS_OUTREACH if show == "outreach" else None, search=q or None
    )
    if show == "outreach":  # a letter is only worth mailing before the first hearing
        rows = [r for r in rows if r.days_to_hearing is None or r.days_to_hearing >= 0]
    courts = sorted({r.case.court_id for r in rows})
    if court:
        rows = [r for r in rows if r.case.court_id == court]
    printed = _last_printed(db)
    parties = []
    for r in rows:
        tenants = [p for p in r.case.parties if p.role == TENANT]
        landlords = [p for p in r.case.parties if p.role == LANDLORD]
        for i, p in enumerate(tenants + landlords):
            parties.append(
                {
                    "row": r,
                    "party": p,
                    "first": i == 0,
                    "label": f"Tenant {i + 1}" if p.role == TENANT else "Landlord",
                    "name": p.full_name or r.case.plaintiff.label,
                    "address": mailing_lines(r.case.mailing_address) if p.role == TENANT else [],
                    "url": party_url(p),
                    "printed": printed.get(p.id),
                }
            )
    return render(
        request,
        "admin/letters.html",
        parties=parties,
        n_cases=len(rows),
        show=show,
        shows=SHOW,
        court=court,
        courts=courts,
        q=q,
        max_print=MAX_PRINT,
    )


@router.get("/parties/{party_id}/qr.png")
def party_qr(party_id: int, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    party = _visible_party(db, party_id, user)
    return Response(qr_png(party_url(party)), media_type="image/png")


def _print(request: Request, db: Session, user: User, parties: list[Party]):
    for party in parties:
        log(db, user, "print_letter", case=party.case, details={"party_id": party.id})
    db.commit()
    return render(
        request,
        "admin/letter.html",
        letters=[_letter(p) for p in parties],
        t_en=translator("en"),
        t_es=translator("es"),
    )


@router.get("/parties/{party_id}/letter")
def party_letter(
    request: Request, party_id: int, user: User = Depends(admin_only), db: Session = Depends(get_db)
):
    return _print(request, db, user, [_visible_party(db, party_id, user)])


@router.get("/letters/print")
def print_letters(
    request: Request,
    party: list[int] = Query(default=[]),
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    ids = list(dict.fromkeys(party))[:MAX_PRINT]  # keep the order, drop repeats
    if not ids:
        raise HTTPException(status_code=400, detail="Tick at least one party to print.")
    return _print(request, db, user, [_visible_party(db, i, user) for i in ids])
