"""Keep the synthetic demo current by moving every demo date forward to today.

The demo data is generated around one "anchor" day (anchor_date in data/demo/demo_cases.json).
Left alone, the docket ages: hearings slide into the past and the queue fills with past-due
cases. When this is switched on (demo_keep_dates_current in config/app.yaml), every date in the
database moves forward by the days since the anchor, so the demo always looks the way it did on
the day it was built, with today's date. Synthetic data only (hard rule 1): never switch this on
for real court data.

- The demo export files (data/demo/*.csv, committed to the repo) are left as generated. When one
  is imported from the Import page, its dates are moved by the same number of days first.
- How far the data has moved is kept in data/.demo_dates.json (not committed).
- Logs of what really happened are not moved: the audit log, uploads (import runs), model
  trainings and the score history keep their true dates.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import Date, DateTime, select, text

from core import clock
from core.db import get_engine, new_session
from core.settings import get_settings

NOT_MOVED = {"audit_log", "import_runs", "training_runs", "case_scores"}
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?$")
_lock = threading.Lock()
_checked_on: date | None = None


def _state_file() -> Path:
    return get_settings().data_dir / ".demo_dates.json"


def generated_anchor() -> date | None:
    """The day the demo data was generated for, or None when there's no demo data."""
    path = get_settings().demo_dir / "demo_cases.json"
    try:
        return date.fromisoformat(json.loads(path.read_text())["anchor_date"])
    except (OSError, KeyError, ValueError, TypeError):
        return None


def current_anchor() -> date | None:
    """The day the database currently represents (the generated day plus any moves so far)."""
    generated = generated_anchor()
    if generated is None:
        return None
    try:
        state = json.loads(_state_file().read_text())
        if date.fromisoformat(state["anchor_date"]) == generated:  # same seed as the database
            return max(generated, date.fromisoformat(state["moved_to"]))
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return generated


def offset_days() -> int:
    """Days the database has been moved since the demo files were generated."""
    generated, current = generated_anchor(), current_anchor()
    return (current - generated).days if generated and current else 0


def _shift_text(value: str, days: int) -> str:
    """Move an ISO date or date-time string (as the export files write it) by whole days."""
    if not days or not value or not _ISO.match(value):
        return value
    if len(value) == 10:
        return (date.fromisoformat(value) + timedelta(days=days)).isoformat()
    sep = value[10]
    moved = datetime.fromisoformat(value.replace(" ", "T")) + timedelta(days=days)
    return moved.isoformat(sep=sep, timespec="minutes" if len(value) == 16 else "seconds")


def _rows(path: Path) -> tuple[list[str], list[dict]]:
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def _moved(row: dict, days: int) -> dict:
    return {k: _shift_text(v or "", days) for k, v in row.items()}


def export_for_import(path: Path) -> bytes:
    """A demo export with its dates moved to match the database, ready to import."""
    fields, rows = _rows(path)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(_moved(row, offset_days()) for row in rows)
    return out.getvalue().encode()


def roll_forward(today: date | None = None) -> int:
    """Move the demo data forward so it represents today. Returns the days moved (0 = none)."""
    from core.importer import row_hash, validate_row
    from core.models import Base, Case

    today = today or clock.today()
    generated, current = generated_anchor(), current_anchor()
    if generated is None or current is None or today <= current:
        return 0
    days = (today - current).days
    before, after = (current - generated).days, (today - generated).days

    # 1. Every date column in every table except the audit log, in one transaction.
    with get_engine().begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name in NOT_MOVED:
                continue
            for col in table.columns:
                if isinstance(col.type, DateTime):
                    # SQLite stores "YYYY-MM-DD HH:MM:SS.ffffff"; keep the fraction as stored.
                    expr = f"datetime({col.name}, :shift) || substr({col.name}, 20)"
                elif isinstance(col.type, Date):
                    expr = f"date({col.name}, :shift)"
                else:
                    continue
                conn.execute(
                    text(
                        f"UPDATE {table.name} SET {col.name} = {expr} WHERE {col.name} IS NOT NULL"
                    ),
                    {"shift": f"+{days} days"},
                )

    # 2. Importing a demo export later must still find unchanged rows unchanged: move each
    #    stored row fingerprint along with the export row it was taken from.
    demo_dir = get_settings().demo_dir
    with new_session() as session:
        cases = {c.case_number: c for c in session.scalars(select(Case))}
        for path in sorted(demo_dir.glob("*.csv")):
            for row in _rows(path)[1]:
                case = cases.get((row.get("case_number") or "").strip().upper())
                if case is None:
                    continue
                old_rec, _ = validate_row(_moved(row, before))
                new_rec, _ = validate_row(_moved(row, after))
                if old_rec and new_rec and case.row_hash == row_hash(old_rec):
                    case.row_hash = row_hash(new_rec)
        session.commit()

    # 3. Record the move last. If the app stopped between step 1 and here, the next start would
    #    move the database again; acceptable for synthetic demo data (on Render every start
    #    begins again from the data built into the image).
    state = {"anchor_date": generated.isoformat(), "moved_to": today.isoformat()}
    tmp = _state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
    os.replace(tmp, _state_file())
    return days


def check_due() -> bool:
    """True until today's check has run (cheap: no database access)."""
    return _checked_on != clock.today()


def keep_current() -> int:
    """Roll the demo forward at most once per day (called before requests)."""
    global _checked_on
    if not get_settings().demo_keep_dates_current:
        return 0
    today = clock.today()
    if _checked_on == today:
        return 0
    with _lock:
        if _checked_on == today:
            return 0
        days = roll_forward(today)
        _checked_on = today
        return days


def reset_check() -> None:
    """Forget the daily check (tests change the date)."""
    global _checked_on
    _checked_on = None
