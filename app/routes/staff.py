"""Judge's pages: the call queue and the case page, both read-only.

Restricted (confidential/sealed) cases are hidden from judges at the query level and their
URLs return 404. Admins have no call queue or case pages: they manage the uploads, the model
and the party links and letters (app/routes/admin.py, app/routes/outreach.py). Every case view
is written to the audit log.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user, require_roles
from app.deps import get_db
from app.i18n import translator
from app.presenters import landlord_rows, submission_rows, tenant_rows
from app.templating import render
from core import clock
from core.audit import log
from core.constants import ADMIN, CASE_VIEWERS, IN_DIVERSION, LANDLORD, TENANT, TERMINAL_STATUSES
from core.intake import pending_submissions
from core.models import (
    CallLog,
    Case,
    CaseScore,
    FeedChange,
    LandlordResponse,
    ReconciliationFlag,
    StatusHistory,
    TenantResponse,
    User,
)
from core.queue import SORT_DEFAULT_DIR, SORTS, call_list, can_see_restricted, get_visible_case
from core.status import diversion_dates

router = APIRouter(prefix="/staff")


def _case_or_404(db: Session, case_id: int, user: User) -> Case:
    case = get_visible_case(db, case_id, user.role)
    if case is None:
        if db.get(Case, case_id) is not None:
            log(db, user, "view_denied", details={"case_id": case_id})
            db.commit()
        raise HTTPException(status_code=404, detail="Not found")
    return case


@router.get("")
def staff_home():
    return RedirectResponse("/staff/queue", status_code=303)


@router.get("/queue")
def queue(
    request: Request,
    status: str | None = None,
    potential: str | None = None,
    confidence: str | None = None,
    pathway: str | None = None,
    sort: str | None = None,
    direction: str | None = Query(None, alias="dir"),
    show_closed: str | None = None,
    q: str | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if user.role == ADMIN:
        return RedirectResponse("/admin/ml", status_code=303)  # admins have no call queue
    if user.role not in CASE_VIEWERS:
        raise HTTPException(status_code=403, detail="Your role cannot do this.")
    sort = sort if sort in SORTS else "hearing"
    default_dir = SORT_DEFAULT_DIR[sort]
    direction = direction if direction in ("asc", "desc") else default_dir
    rows = call_list(
        db,
        user.role,
        status=status or None,
        potential=potential or None,
        confidence=confidence or None,
        pathway=pathway or None,
        show_closed=bool(show_closed),
        search=q or None,
        sort=sort,
        reverse=direction != default_dir,
    )
    ctx = dict(
        rows=rows,
        filters={
            "status": status or "",
            "potential": potential or "",
            "confidence": confidence or "",
            "pathway": pathway or "",
            "sort": sort,
            "dir": direction,
            "show_closed": bool(show_closed),
            "q": q or "",
        },
        sees_restricted=can_see_restricted(user.role),
        today=clock.today(),
    )
    template = "staff/_queue_rows.html" if request.headers.get("HX-Request") else "staff/queue.html"
    return render(request, template, **ctx)


def _case_context(db: Session, case: Case, user: User) -> dict:
    t = translator("en")
    tenants = [p for p in case.parties if p.role == TENANT]
    landlord = next((p for p in case.parties if p.role == LANDLORD), None)
    t_resp = {
        r.party_id: r
        for r in db.scalars(select(TenantResponse).where(TenantResponse.case_id == case.id))
    }
    l_resp = db.scalar(select(LandlordResponse).where(LandlordResponse.case_id == case.id))
    score = db.scalar(
        select(CaseScore).where(CaseScore.case_id == case.id, CaseScore.is_current.is_(True))
    )
    # Earlier scores, newest first: each re-score (new answers, an approved model) keeps the
    # previous one, so the judge can see how the chance changed and with which model.
    score_history = db.scalars(
        select(CaseScore)
        .where(CaseScore.case_id == case.id, CaseScore.is_current.is_(False))
        .order_by(CaseScore.computed_at.desc(), CaseScore.id.desc())
        .limit(25)
    ).all()
    history = db.scalars(
        select(StatusHistory).where(StatusHistory.case_id == case.id).order_by(StatusHistory.at)
    ).all()
    changes = db.scalars(
        select(FeedChange).where(FeedChange.case_id == case.id).order_by(FeedChange.id)
    ).all()
    flags = db.scalars(
        select(ReconciliationFlag)
        .where(ReconciliationFlag.case_id == case.id)
        .order_by(ReconciliationFlag.created_at.desc())
    ).all()
    calls = db.scalars(
        select(CallLog).where(CallLog.case_id == case.id).order_by(CallLog.at.desc())
    ).all()
    users = {u.id: u for u in db.scalars(select(User))}
    days = (case.hearing_datetime.date() - clock.today()).days if case.hearing_datetime else None
    return dict(
        case=case,
        tenants=[
            {
                "party": p,
                "resp": t_resp.get(p.id),
                "rows": tenant_rows(t_resp[p.id], t) if p.id in t_resp else [],
            }
            for p in tenants
        ],
        landlord={
            "party": landlord,
            "resp": l_resp,
            "rows": landlord_rows(l_resp, t) if l_resp else [],
        },
        pending=[
            {**item, "rows": submission_rows(item["sub"].role_claimed, item["sub"].answers, t)}
            for item in pending_submissions(db, case)
        ],
        score=score,
        score_history=score_history,
        history=history,
        changes=changes,
        flags=flags,
        calls=calls,
        users=users,
        days=days,
        diversion=diversion_dates(case.stay_start_date)
        if case.working_status == IN_DIVERSION
        else None,
        terminal=case.working_status in TERMINAL_STATUSES,
        today=clock.today(),
    )


@router.get("/cases/{case_id}")
def case_page(
    request: Request,
    case_id: int,
    user: User = Depends(require_roles(*CASE_VIEWERS)),
    db: Session = Depends(get_db),
):
    case = _case_or_404(db, case_id, user)
    log(db, user, "view_case", case=case)
    db.commit()
    return render(request, "staff/case.html", **_case_context(db, case, user))
