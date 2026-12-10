"""Admin pages: the ML dashboard, the two data uploads, retraining with a champion-vs-challenger
check and approval, the training log, plus the audit log and the evaluation reports.

Admins manage the data and the model; they have no call queue or case pages. In a real court
the uploads would be replaced by the automatic daily feed from the case management system.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth import check_csrf, require_roles
from app.deps import get_db
from app.templating import render
from core import clock, training
from core.audit import log
from core.constants import ADMIN, HIGH, LOW, MEDIUM, NO_RESPONSE, TERMINAL_EVENTS
from core.features import FEATURE_COLUMNS
from core.importer import EXPORT_COLUMNS, REQUIRED_COLUMNS, import_csv
from core.models import AuditLog, Case, CaseScore, ImportRun, ReconciliationFlag, TrainingRun, User
from core.queue import can_see_restricted
from core.scoring_service import load_model
from core.settings import get_settings

router = APIRouter(prefix="/admin")
admin_only = require_roles(ADMIN)
MAX_UPLOAD = 20 * 1024 * 1024
UPLOAD_EVERY_DAYS = 14  # the prototype's biweekly upload; a real court feeds data daily
UPLOAD_KINDS = {
    "closed": "Closed cases (for retraining)",
    "new": "New cases (to score)",
}
BUSY_MESSAGE = (
    "The database was busy, so nothing was imported. Wait a moment and upload the file again."
)
FEATURE_LABELS = {
    "landlord_rate": "Landlord's track record",
    "prior_filings_12m": "Prior filings (12 months)",
    "plaintiff_attorney": "Landlord has a lawyer",
    "defendant_count": "Number of tenants",
    "log_amount": "Amount claimed (log $)",
    "amount_unknown": "Amount unknown ($10,000 cap)",
    "days_to_hearing": "Days to first hearing",
}


def _status(value, ok, warn, higher_is_better=True) -> str:
    """'ok' (green), 'warn' (amber) or 'bad' (red) for a metric against its targets."""
    if value is None:
        return "none"
    if higher_is_better:
        return "ok" if value >= ok else "warn" if value >= warn else "bad"
    return "ok" if value <= ok else "warn" if value <= warn else "bad"


@router.get("")
@router.get("/")
def admin_home(user: User = Depends(admin_only)):
    return RedirectResponse("/admin/ml", status_code=303)


# --- ML dashboard -----------------------------------------------------------------------------


@router.get("/ml")
def ml_dashboard(request: Request, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    model = load_model()
    weights, metrics, run = [], None, None
    if model is not None:
        biggest = max((abs(c) for c in model.coef), default=1.0) or 1.0
        for name, coef, mean, std in zip(
            model.feature_names, model.coef, model.means, model.stds, strict=True
        ):
            label = FEATURE_LABELS.get(name) or (
                f"Court {name.removeprefix('court_')} (vs {model.court_reference})"
                if name.startswith("court_")
                else name
            )
            weights.append(
                {
                    "label": label,
                    "coef": coef,
                    "mean": mean,
                    "std": std,
                    "width": round(abs(coef) / biggest * 50, 1),
                    "is_court": name.startswith("court_"),
                }
            )
        weights.sort(key=lambda w: -abs(w["coef"]))
        run = db.scalar(
            select(TrainingRun)
            .where(
                TrainingRun.challenger_version == model.version,
                TrainingRun.status.in_(("approved", "initial")),
            )
            .order_by(TrainingRun.id.desc())
        )
        if run and run.challenger_metrics:
            metrics = run.challenger_metrics
        else:  # a model without a log entry: use the numbers saved with it
            at = (model.metrics or {}).get("validation_at_high", {})
            metrics = {**at, "auc": (model.metrics or {}).get("auc")}

    tiles = []
    if metrics:
        base = model.base_rate if model else 0.5
        tiles = [
            {
                "name": "Recall at High",
                "value": metrics.get("recall"),
                "status": _status(metrics.get("recall"), 0.95, 0.90),
                "help": "Share of cases that settled that were placed in High. Target 95%.",
            },
            {
                "name": "False alarm rate",
                "value": metrics.get("fpr"),
                "status": _status(metrics.get("fpr"), 0.60, 0.80, higher_is_better=False),
                "help": "Share of cases that didn't settle but were still placed in High. "
                "Lower is better.",
            },
            {
                "name": "Precision",
                "value": metrics.get("precision"),
                "status": _status(metrics.get("precision"), base + 0.10, base),
                "help": f"Share of High cases that settled (all cases: {base:.0%}).",
            },
            {
                "name": "AUC",
                "value": metrics.get("auc"),
                "status": _status(metrics.get("auc"), 0.75, 0.65),
                "help": "How well the model ranks cases (0.5 = coin flip, 1.0 = perfect).",
                "plain": True,
            },
        ]

    # How the open cases are spread across the bands and chances right now.
    open_scores = db.scalars(
        select(CaseScore)
        .join(Case, Case.id == CaseScore.case_id)
        .where(CaseScore.is_current.is_(True), Case.latest_event.not_in(TERMINAL_EVENTS))
    ).all()
    n_open = db.scalar(
        select(func.count()).select_from(Case).where(Case.latest_event.not_in(TERMINAL_EVENTS))
    )
    bands = Counter(s.potential for s in open_scores)
    band_rows = [
        {"name": name, "count": bands.get(name, 0), "cls": cls}
        for name, cls in ((HIGH, "high"), (MEDIUM, "medium"), (LOW, "low"), (NO_RESPONSE, "noresp"))
    ]
    buckets = [0] * 10
    for s in open_scores:
        buckets[min(int(s.final_prob * 10), 9)] += 1
    top = max(buckets) or 1
    histogram = [
        {"label": f"{i * 10}–{i * 10 + 10}%", "count": n, "height": round(n / top * 100)}
        for i, n in enumerate(buckets)
    ]
    versions = Counter(s.model_version for s in open_scores)
    return render(
        request,
        "admin/ml.html",
        model=model,
        run=run,
        tiles=tiles,
        weights=weights,
        n_open=n_open,
        n_scored=len(open_scores),
        band_rows=band_rows,
        histogram=histogram,
        versions=versions,
        mean_base=(sum(s.base_prob for s in open_scores) / len(open_scores))
        if open_scores
        else None,
        mean_final=(sum(s.final_prob for s in open_scores) / len(open_scores))
        if open_scores
        else None,
        layer2=get_settings().scoring["layer2"],
        feature_count=len(FEATURE_COLUMNS),
    )


# --- uploads ----------------------------------------------------------------------------------


def _upload_state(db: Session) -> list[dict]:
    today = clock.today()
    out = []
    for kind, title in UPLOAD_KINDS.items():
        last = db.scalar(
            select(ImportRun).where(ImportRun.kind == kind).order_by(ImportRun.id.desc())
        )
        if last is None:
            state, note = "none", "No upload yet."
        else:
            age = (today - last.imported_at.date()).days
            due = last.imported_at.date() + timedelta(days=UPLOAD_EVERY_DAYS)
            if age <= UPLOAD_EVERY_DAYS:
                state, note = "ok", f"Up to date. Next upload due {due:%b %d}."
            else:
                state, note = "warn", f"Due: the last upload was {age} days ago."
        out.append({"kind": kind, "title": title, "last": last, "state": state, "note": note})
    return out


def _render_uploads(request: Request, db: Session, *, error: str | None = None, status=200):
    runs = db.scalars(
        select(ImportRun).where(ImportRun.kind.is_not(None)).order_by(ImportRun.id.desc()).limit(20)
    ).all()
    return render(
        request,
        "admin/uploads.html",
        status_code=status,
        uploads=_upload_state(db),
        runs=runs,
        kinds=UPLOAD_KINDS,
        every=UPLOAD_EVERY_DAYS,
        error=error,
        required=REQUIRED_COLUMNS,
        columns=EXPORT_COLUMNS,
    )


@router.get("/uploads")
def uploads_page(request: Request, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    return _render_uploads(request, db)


@router.post("/uploads/{kind}", dependencies=[Depends(check_csrf)])
async def upload(
    request: Request,
    kind: str,
    file: UploadFile = File(...),
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    if kind not in UPLOAD_KINDS:
        raise HTTPException(status_code=404, detail="Not found")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="File too large")
    filename = Path(file.filename or "upload.csv").name
    try:
        run = import_csv(db, data, filename=filename, user_id=user.id, kind=kind)
        log(db, user, "upload", details={"import_id": run.id, "file": filename, "kind": kind})
        db.commit()
    except OperationalError as exc:  # SQLite stayed locked past the busy timeout
        if "locked" not in str(exc).lower():
            raise
        db.rollback()
        return _render_uploads(request, db, error=BUSY_MESSAGE, status=503)
    return RedirectResponse(f"/admin/imports/{run.id}", status_code=303)


@router.get("/imports/{run_id}")
def import_report(
    request: Request,
    run_id: int,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    run = db.get(ImportRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Not found")
    flags = db.scalars(
        select(ReconciliationFlag)
        .where(ReconciliationFlag.import_id == run.id)
        .order_by(ReconciliationFlag.id)
    ).all()
    cases = {
        c.id: c for c in db.scalars(select(Case).where(Case.id.in_([f.case_id for f in flags])))
    }
    show_restricted = can_see_restricted(user.role)
    visible_flags = [
        (f, cases.get(f.case_id))
        for f in flags
        if show_restricted or not cases.get(f.case_id).is_restricted
    ]
    return render(
        request,
        "admin/import_report.html",
        run=run,
        flags=visible_flags,
        hidden_flags=len(flags) - len(visible_flags),
        kinds=UPLOAD_KINDS,
    )


# --- retraining -------------------------------------------------------------------------------


@router.get("/retrain")
def retrain_page(request: Request, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    latest = db.scalar(
        select(TrainingRun).where(TrainingRun.status != "initial").order_by(TrainingRun.id.desc())
    )
    closed_cases = db.scalar(
        select(func.count()).select_from(Case).where(Case.latest_event.in_(TERMINAL_EVENTS))
    )
    rules = get_settings().scoring.get("retrain", {})
    return render(
        request,
        "admin/retrain.html",
        model=load_model(),
        latest=latest,
        running=latest is not None and latest.status in training.RUNNING,
        closed_cases=closed_cases,
        uploads=_upload_state(db),
        floor=rules.get("recall_floor", 0.92),
        resamples=rules.get("resamples", 500),
        min_win=rules.get("min_win_share", 0.80),
        sure_win=rules.get("sure_win_share", 0.90),
        target=get_settings().scoring["tiers"]["recall_target"],
    )


@router.post("/retrain", dependencies=[Depends(check_csrf)])
def retrain_start(user: User = Depends(admin_only), db: Session = Depends(get_db)):
    run_id = training.start_training(user.id)
    log(db, user, "retrain_start", details={"run": run_id})
    db.commit()
    return RedirectResponse("/admin/retrain", status_code=303)


@router.post("/retrain/{run_id}/approve", dependencies=[Depends(check_csrf)])
def retrain_approve(run_id: int, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    started = training.start_approval(run_id, user.id)
    if not started:
        raise HTTPException(status_code=409, detail="This model can't be approved.")
    log(db, user, "retrain_approve", details={"run": run_id})
    db.commit()
    return RedirectResponse("/admin/retrain", status_code=303)


@router.post("/retrain/{run_id}/reject", dependencies=[Depends(check_csrf)])
def retrain_reject(run_id: int, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    run = db.get(TrainingRun, run_id)
    if run is None or run.status not in ("pending", "failed_check"):
        raise HTTPException(status_code=409, detail="This model can't be rejected.")
    training.reject(db, run, user.id)
    log(db, user, "retrain_reject", details={"run": run_id})
    db.commit()
    return RedirectResponse("/admin/retrain", status_code=303)


@router.get("/training-log")
def training_log(request: Request, user: User = Depends(admin_only), db: Session = Depends(get_db)):
    runs = db.scalars(select(TrainingRun).order_by(TrainingRun.id.desc()).limit(200)).all()
    names = dict(db.execute(select(User.id, User.username)).all())
    model = load_model()
    return render(
        request,
        "admin/training_log.html",
        runs=runs,
        names=names,
        in_use=model.version if model else None,
        running=any(r.status in training.RUNNING for r in runs),
    )


# --- audit log and evaluation reports ---------------------------------------------------------


@router.get("/audit")
def audit_log(
    request: Request,
    case_id: int | None = None,
    restricted: str | None = None,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(500)
    if case_id:
        q = q.where(AuditLog.case_id == case_id)
    if restricted:
        q = q.where(AuditLog.restricted.is_(True))
    entries = db.scalars(q).all()
    numbers = dict(
        db.execute(
            select(Case.id, Case.case_number).where(
                Case.id.in_({e.case_id for e in entries if e.case_id})
            )
        ).all()
    )
    # Case numbers link back here, filtered to that case: the admin has no case pages.
    case = db.get(Case, case_id) if case_id else None
    return render(
        request,
        "admin/audit.html",
        entries=entries,
        numbers=numbers,
        restricted=bool(restricted),
        case=case,
    )


@router.get("/reports")
def reports(
    request: Request,
    name: str | None = None,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    from core.models import RetentionAggregate

    folder = get_settings().reports_dir
    files = sorted(p.name for p in folder.glob("*.md")) if folder.exists() else []
    chosen = name if name in files else ("summary.md" if "summary.md" in files else None)
    text = (folder / chosen).read_text(encoding="utf-8") if chosen else None
    aggregates = db.scalars(
        select(RetentionAggregate).order_by(RetentionAggregate.month.desc()).limit(50)
    ).all()
    return render(
        request, "admin/reports.html", files=files, chosen=chosen, text=text, aggregates=aggregates
    )


@router.get("/reports/file/{path:path}")
def report_file(path: str, user: User = Depends(admin_only)):
    folder = get_settings().reports_dir.resolve()
    target = (folder / path).resolve()
    if (
        folder not in target.parents
        or not target.is_file()
        or target.suffix not in (".png", ".md", ".csv", ".html")
    ):
        raise HTTPException(status_code=404, detail="Not found")
    response = FileResponse(target)
    if target.suffix == ".html":  # the printable expert packet carries its own inline styles
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'"
        )
    return response
