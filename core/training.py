"""Admin retraining: train a challenger, compare it with the champion, approve or reject.

Plain code on a fixed rule (no AI agent decides anything):

1. Train a **challenger** logistic regression on every closed case, the same way the model in
   use was built: the newest 20% of closed cases (by filing date) are held back, and only cases
   filed *and* closed before them are used to learn the weights.
2. Compare the challenger with the **champion** (the model in use) on those held-back cases,
   500 times over (a paired bootstrap, "re-checks"). Each re-check draws a random sample of the
   held-back cases (with repeats), redraws each model's High line on it to catch 95% of
   settlements, and measures false alarms, recall and precision on the cases the sample left
   out, so a line is never judged on the cases it was drawn on. One fixed split was too noisy:
   on test data it rejected a clearly better model and passed one that was only luckier.
3. The challenger **passes** when it has fewer false alarms than the champion in at least 80%
   of the re-checks ("how sure") and its median recall in the re-checks is at least the recall
   floor (92%). Both numbers live in config/scoring.yaml (retrain).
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


MEASURES = ("recall", "fpr", "precision", "flagged_share")


def _median(stats: list[dict], key: str) -> float | None:
    values = [s[key] for s in stats if not math.isnan(s[key])]
    return float(np.median(values)) if values else None


def recheck(
    y: np.ndarray,
    p_new: np.ndarray,
    p_old: np.ndarray | None,
    *,
    target: float,
    resamples: int,
    seed: int = 7,
) -> dict:
    """Paired re-checks of the held-back cases (see the module docstring, step 2).

    Returns each model's median recall, false alarms, precision and flagged share over the
    re-checks and, when there is a model in use, how often the new one had fewer false alarms
    (win_share) and by how many percentage points (median and the middle 90%)."""
    y = np.asarray(y, dtype=float)
    rng = np.random.default_rng(seed)  # fixed: the same data always gets the same verdict
    n = len(y)
    new_stats, old_stats, diffs = [], [], []
    for _ in range(resamples):
        sample = rng.integers(0, n, n)
        left_out = np.ones(n, dtype=bool)
        left_out[sample] = False
        y_in, y_out = y[sample], y[left_out]
        if len(set(y_in.tolist())) < 2 or len(set(y_out.tolist())) < 2:
            continue
        line = recall_threshold(y_in, p_new[sample], target)
        m_new = metrics_at(y_out, p_new[left_out], line)
        new_stats.append(m_new)
        if p_old is not None:
            line_old = recall_threshold(y_in, p_old[sample], target)
            m_old = metrics_at(y_out, p_old[left_out], line_old)
            old_stats.append(m_old)
            diffs.append(m_new["fpr"] - m_old["fpr"])
    out = {
        "resamples": len(new_stats),
        "new": {k: _median(new_stats, k) for k in MEASURES},
        "old": {k: _median(old_stats, k) for k in MEASURES} if old_stats else None,
        "win_share": None,
    }
    finite = np.array([d for d in diffs if not math.isnan(d)]) * 100
    if finite.size:
        lo, mid, hi = np.percentile(finite, [5, 50, 95])
        out.update(
            win_share=float(np.mean(finite < 0)),
            diff_median=float(mid),
            diff_lo=float(lo),
            diff_hi=float(hi),
        )
    return out


def decide(check: dict, *, floor: float, min_win_share: float) -> tuple[bool, str]:
    """Pass or fail, with the reason in plain words (see the module docstring, step 3)."""
    recall, n = check["new"]["recall"], check["resamples"]
    if recall is None or recall < floor:
        caught = "no" if recall is None else f"{recall:.0%}"
        return False, f"In the re-checks it catches {caught} of settlements (needs {floor:.0%})."
    win = check.get("win_share")
    if win is None:
        return True, (
            f"No model in use yet; the new model catches {recall:.0%} of settlements "
            f"in {n} re-checks."
        )
    change = check["diff_median"]
    if abs(change) < 0.05:
        typical = "typically no change"
    else:
        typical = f"typically {abs(change):.1f} points {'fewer' if change < 0 else 'more'}"
    if win >= min_win_share:
        return True, (
            f"Fewer false alarms in {win:.0%} of {n} re-checks ({typical}), "
            f"while still catching {recall:.0%} of settlements."
        )
    return False, (
        f"Fewer false alarms in only {win:.0%} of {n} re-checks (needs {min_win_share:.0%}; "
        f"{typical}), so it isn't clearly better than the model in use."
    )


# --- the jobs ---------------------------------------------------------------------------------


def train_challenger(run_id: int) -> None:
    """Train, compare and record. Leaves the run 'pending', 'failed_check' or 'error'."""
    from core.scoring_service import cases_frame, load_model

    settings = get_settings()
    cfg = settings.scoring
    target = float(cfg["tiers"]["recall_target"])
    rules = cfg.get("retrain", {})
    floor = float(rules.get("recall_floor", target - 0.03))
    resamples = int(rules.get("resamples", 500))
    min_win = float(rules.get("min_win_share", 0.80))
    sure_win = float(rules.get("sure_win_share", 0.90))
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

        champion = load_model()
        p_old = champion.predict(feats.loc[val_idx]) if champion else None
        check = recheck(y_val, p_val, p_old, target=target, resamples=resamples)
        passes, verdict = decide(check, floor=floor, min_win_share=min_win)
        chall_m = _clean(
            {**check["new"], "line": challenger.threshold_high, "auc": _auc(y_val, p_val)}
        )
        champ_m = (
            _clean({**check["old"], "line": champion.threshold_high, "auc": _auc(y_val, p_old)})
            if champion and check["old"]
            else None
        )
        confidence = {
            k: check.get(k) for k in ("resamples", "win_share", "diff_median", "diff_lo", "diff_hi")
        }
        confidence.update(min_win_share=min_win, sure_win_share=sure_win, recall_floor=floor)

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
            run.confidence = confidence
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
