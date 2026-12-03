"""Admin retraining: train a challenger, compare it with the champion, approve or reject.

Plain code on a fixed rule (no AI agent decides anything):

1. Train a **challenger** logistic regression on every closed case, the same way the model in
   use was built: the newest 20% of closed cases (by filing date) are held back, and only cases
   filed *and* closed before them are used to learn the weights.
2. Compare the challenger with the **champion** (the model in use) on those held-back cases.
   They are split into two halves. On half A each model's High line is re-drawn to keep the
   recall target (95%); half B then measures recall, false alarms, precision and AUC with that
   line, so the line is never judged on the cases it was drawn on.
3. The challenger **passes** when it raises fewer false alarms than the champion on half A
   (ties go to the higher AUC) and still catches at least the recall floor of settlements on
   half B. Rule and floor live in config/scoring.yaml (retrain).
4. An admin **approves** a challenger that passed (it becomes the model in use and every open
   case is re-scored; earlier scores are kept as history) or **rejects** it.

Training and approving run in a background thread so the page never times out on a small
server; the pages refresh themselves while a job is running.
"""

from __future__ import annotations

import math
import shutil
import threading
from pathlib import Path

import numpy as np
from sklearn.metrics import roc_auc_score
from sqlalchemy import select

from core import clock
from core.constants import TERMINAL_EVENTS
from core.db import session_scope
from core.features import compute_features
from core.model import BaseModel, fit_model, metrics_at, recall_threshold, set_thresholds
from core.models import Case, TrainingRun
from core.settings import get_settings

RUNNING = ("training", "approving")
_job_lock = threading.Lock()


# --- model files ------------------------------------------------------------------------------


def versions_dir() -> Path:
    return get_settings().model_path.parent / "versions"


def version_path(version: str) -> Path:
    return versions_dir() / f"{version}.json"


def keep_version(model: BaseModel) -> Path:
    """Every trained model is kept, so any score can be traced to the model that made it."""
    path = version_path(model.version)
    path.parent.mkdir(parents=True, exist_ok=True)
    model.save(path)
    return path


# --- shared pieces ----------------------------------------------------------------------------


def _auc(y: np.ndarray, p: np.ndarray) -> float:
    return float(roc_auc_score(y, p)) if len(set(y.tolist())) == 2 else float("nan")


def _clean(metrics: dict) -> dict:
    """JSON-safe numbers (NaN -> None)."""
    return {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in metrics.items()}


def split_closed(frame):
    """The time split used for every model: (closed, feats, train_idx, val_idx, val_start)."""
    cfg = get_settings().scoring["model"]
    closed = frame[frame["resolved"].notna()].sort_values("filing_date")
    feats = compute_features(closed, frame)
    n_val = max(1, int(round(len(closed) * cfg["validation_share"])))
    val_idx = closed.index[-n_val:]
    val_start = closed.loc[val_idx, "filing_date"].min()
    train_mask = (closed["filing_date"] < val_start) & (closed["disposition_date"] < val_start)
    train_idx = closed.index[train_mask.to_numpy()]
    return closed, feats, train_idx, val_idx, val_start


def _compare(model: BaseModel, feats_a, y_a, feats_b, y_b, target: float) -> dict:
    """Re-draw the High line on half A, then measure on half B (see the module docstring)."""
    p_a, p_b = model.predict(feats_a), model.predict(feats_b)
    line = recall_threshold(y_a, p_a, target)
    on_a = metrics_at(y_a, p_a, line)
    on_b = metrics_at(y_b, p_b, line)
    return _clean(
        {
            "line": line,
            "fpr_a": on_a["fpr"],
            "auc_a": _auc(y_a, p_a),
            "recall": on_b["recall"],
            "fpr": on_b["fpr"],
            "precision": on_b["precision"],
            "flagged_share": on_b["flagged_share"],
            "auc": _auc(y_b, p_b),
        }
    )


def _decide(champ: dict | None, chall: dict, floor: float) -> tuple[bool, str]:
    if chall["recall"] is None or chall["recall"] < floor:
        caught = "no" if chall["recall"] is None else f"{chall['recall']:.1%}"
        return False, f"It catches {caught} of settlements on the check cases (needs {floor:.0%})."
    if champ is None:
        return True, "No model in use yet; the challenger meets the recall floor."
    new_fpr = chall["fpr_a"] if chall["fpr_a"] is not None else 1.0
    old_fpr = champ["fpr_a"] if champ["fpr_a"] is not None else 1.0
    better = new_fpr < old_fpr - 1e-9
    tie = abs(new_fpr - old_fpr) <= 1e-9
    if better or (tie and (chall["auc_a"] or 0) > (champ["auc_a"] or 0)):
        return True, (
            f"Fewer false alarms ({new_fpr:.1%} vs {old_fpr:.1%}) "
            f"while still catching {chall['recall']:.1%} of settlements."
        )
    return False, (
        f"No fewer false alarms than the model in use ({new_fpr:.1%} vs {old_fpr:.1%}), "
        "so it isn't an improvement."
    )


# --- the jobs ---------------------------------------------------------------------------------


def train_challenger(run_id: int) -> None:
    """Train, compare and record. Leaves the run 'pending', 'failed_check' or 'error'."""
    from core.scoring_service import cases_frame, load_model

    settings = get_settings()
    cfg = settings.scoring
    target = float(cfg["tiers"]["recall_target"])
    floor = float(cfg.get("retrain", {}).get("recall_floor", target - 0.03))
    try:
        with session_scope() as session:
            frame = cases_frame(session)
        closed, feats, train_idx, val_idx, val_start = split_closed(frame)
        y_train = closed.loc[train_idx, "resolved"].to_numpy()
        y_val = closed.loc[val_idx, "resolved"].to_numpy()
        if len(train_idx) < 50 or len(val_idx) < 20 or len(set(y_train)) < 2:
            raise ValueError(
                f"Not enough closed cases to train on ({len(train_idx)} for training, "
                f"{len(val_idx)} to check). Upload more closed cases first."
            )
        challenger = fit_model(
            feats.loc[train_idx],
            y_train,
            C=float(cfg["model"]["C"]),
            version=clock.now().strftime("base-%Y%m%d-%H%M%S"),
        )
        p_val = challenger.predict(feats.loc[val_idx])
        set_thresholds(
            challenger,
            y_val,
            p_val,
            recall_target=target,
            medium_recall_target=cfg["tiers"]["medium_recall_target"],
        )
        challenger.metrics = {
            "n_train": int(len(train_idx)),
            "n_validation": int(len(val_idx)),
            "validation_from": str(val_start.date()),
            "validation_at_high": metrics_at(y_val, p_val, challenger.threshold_high),
            "auc": _auc(y_val, p_val),
        }
        keep_version(challenger)

        # Half A / half B: alternate the held-back cases in filing order.
        val_sorted = list(val_idx)
        idx_a, idx_b = val_sorted[0::2], val_sorted[1::2]
        y_a = closed.loc[idx_a, "resolved"].to_numpy()
        y_b = closed.loc[idx_b, "resolved"].to_numpy()
        feats_a, feats_b = feats.loc[idx_a], feats.loc[idx_b]
        chall_m = _compare(challenger, feats_a, y_a, feats_b, y_b, target)
        champion = load_model()
        champ_m = _compare(champion, feats_a, y_a, feats_b, y_b, target) if champion else None
        passes, verdict = _decide(champ_m, chall_m, floor)

        with session_scope() as session:
            run = session.get(TrainingRun, run_id)
            run.finished_at = clock.now()
            run.challenger_version = challenger.version
            run.champion_version = champion.version if champion else None
            run.n_train = int(len(train_idx))
            run.n_compare = int(len(val_idx))
            run.compare_from = val_start.date()
            run.champion_metrics = champ_m
            run.challenger_metrics = chall_m
            run.passes = passes
            run.verdict = verdict
            run.status = "pending" if passes else "failed_check"
            if passes:  # only one challenger waits for approval at a time
                for other in session.scalars(
                    select(TrainingRun).where(
                        TrainingRun.status == "pending", TrainingRun.id != run_id
                    )
                ):
                    other.status = "superseded"
    except Exception as exc:  # noqa: BLE001 - shown to the admin, never swallowed silently
        with session_scope() as session:
            run = session.get(TrainingRun, run_id)
            run.finished_at = clock.now()
            run.status = "error"
            run.error = str(exc)[:1000]


def approve(run_id: int, user_id: int | None) -> None:
    """Make the challenger the model in use and re-score every open case."""
    from core.scoring_service import _model_cache, rescore_cases

    with session_scope() as session:
        run = session.get(TrainingRun, run_id)
        version = run.challenger_version
    target = get_settings().model_path
    previous = target.read_bytes() if target.exists() else None
    try:
        tmp = target.with_suffix(".tmp")
        shutil.copyfile(version_path(version), tmp)
        tmp.replace(target)
        _model_cache.pop(str(target), None)
        with session_scope() as session:
            open_ids = list(
                session.scalars(select(Case.id).where(Case.latest_event.not_in(TERMINAL_EVENTS)))
            )
            rescore_cases(session, open_ids, force_base=True)
        with session_scope() as session:
            run = session.get(TrainingRun, run_id)
            run.status = "approved"
            run.decided_at = clock.now()
            run.decided_by = user_id
            for other in session.scalars(
                select(TrainingRun).where(TrainingRun.status == "pending", TrainingRun.id != run_id)
            ):
                other.status = "superseded"
    except Exception as exc:  # noqa: BLE001
        if previous is not None:  # put the model in use back
            target.write_bytes(previous)
            _model_cache.pop(str(target), None)
        with session_scope() as session:
            run = session.get(TrainingRun, run_id)
            run.status = "error"
            run.error = f"Approval failed, the previous model is still in use: {exc}"[:1000]


def reject(session, run: TrainingRun, user_id: int | None) -> None:
    run.status = "rejected"
    run.decided_at = clock.now()
    run.decided_by = user_id


def record_initial(model: BaseModel) -> None:
    """Log the model built with the demo data as the first entry of the training log."""
    keep_version(model)
    m = model.metrics or {}
    at = m.get("validation_at_high", {})
    with session_scope() as session:
        session.add(
            TrainingRun(
                started_at=clock.now(),
                finished_at=clock.now(),
                status="initial",
                challenger_version=model.version,
                n_train=m.get("n_train"),
                n_compare=m.get("n_validation"),
                challenger_metrics=_clean(
                    {
                        "line": model.threshold_high,
                        "recall": at.get("recall"),
                        "fpr": at.get("fpr"),
                        "precision": at.get("precision"),
                        "flagged_share": at.get("flagged_share"),
                        "auc": m.get("auc"),
                    }
                ),
                passes=True,
                verdict="First model, built with the demo data.",
                decided_at=clock.now(),
            )
        )


# --- background jobs --------------------------------------------------------------------------


def busy(session) -> TrainingRun | None:
    return session.scalar(select(TrainingRun).where(TrainingRun.status.in_(RUNNING)))


def _background(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def start_training(user_id: int | None) -> int | None:
    """Start a retraining in the background. Returns the run id, or None if a job is running."""
    with _job_lock, session_scope() as session:
        if busy(session):
            return None
        run = TrainingRun(started_at=clock.now(), status="training", user_id=user_id)
        session.add(run)
        session.flush()
        run_id = run.id
    _background(train_challenger, run_id)
    return run_id


def start_approval(run_id: int, user_id: int | None) -> bool:
    with _job_lock, session_scope() as session:
        run = session.get(TrainingRun, run_id)
        if run is None or run.status != "pending" or not run.passes or busy(session):
            return False
        run.status = "approving"
    _background(approve, run_id, user_id)
    return True
