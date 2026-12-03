"""Dashboard behaviour: sign-in, roles, CSRF, call log, statuses, diversion checklist, import."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from core.constants import INVITED, TENANT
from core.models import AuditLog, CallLog, Case, FallbackSubmission, ReconciliationFlag
from core.status import refresh_status
from tests.factories import csv_bytes, import_rows, login, row, tenant_form


def _case(session, n=1) -> Case:
    session.expire_all()
    return session.scalar(select(Case).where(Case.case_number == f"97K01-2603-EV-{n:06d}"))


def test_staff_pages_require_sign_in(client):
    resp = client.get("/staff/queue", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def test_paused_roles_cannot_sign_in(client, monkeypatch):
    from core.db import session_scope
    from core.settings import reset_settings
    from core.users import DEMO_USERS, create_demo_users

    with session_scope() as s:
        create_demo_users(s)
    monkeypatch.setenv("ACTIVE_STAFF_ROLES", "judge")
    reset_settings()
    passwords = {u: p for u, _d, _r, p in DEMO_USERS}
    page = client.get("/login").text
    assert "Testing mode: only judge sign-in is turned on." in page
    for name in ("facilitator", "admin"):
        resp = client.post("/login", data={"username": name, "password": passwords[name]})
        assert resp.status_code == 403 and "paused" in resp.text, name
    resp = client.post("/login", data={"username": "admin", "password": "wrong"})
    assert resp.status_code == 401  # a wrong password never reveals the pause
    resp = client.post("/login", data={"username": "judge", "password": passwords["judge"]})
    assert resp.status_code == 200 and "Demo Judge" in resp.text


def test_paused_role_is_signed_out_of_an_open_session(client, monkeypatch):
    from core.settings import reset_settings

    login(client, "admin")
    assert client.get("/staff/queue").status_code == 200
    monkeypatch.setenv("ACTIVE_STAFF_ROLES", "judge")
    reset_settings()
    resp = client.get("/staff/queue", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def test_active_roles_come_from_app_config_when_no_override(monkeypatch):
    from core.settings import get_settings, load_yaml, reset_settings

    monkeypatch.delenv("ACTIVE_STAFF_ROLES", raising=False)
    reset_settings()
    configured = load_yaml("app.yaml").get("active_staff_roles")
    expected = set(configured) if configured else {"facilitator", "judge", "admin"}
    assert get_settings().active_staff_roles == expected


def test_wrong_password_rejected(client):
    login(client, "judge")  # creates the demo users
    client.post("/logout")
    resp = client.post("/login", data={"username": "judge", "password": "nope"})
    assert resp.status_code == 401


def test_clerk_role_is_removed(session, client):
    """The clerk role was removed: no demo account, and an old clerk account can't sign in."""
    from core.constants import ROLES
    from core.models import User
    from core.security import hash_password
    from core.users import DEMO_USERS, create_demo_users

    assert "clerk" not in ROLES and all(u[2] != "clerk" for u in DEMO_USERS)
    old = User(username="clerk", display_name="Old", role="clerk", password_hash=hash_password("x"))
    session.add(old)
    session.commit()
    resp = client.post("/login", data={"username": "clerk", "password": "x"})
    assert resp.status_code == 403 and "This account has been removed." in resp.text
    create_demo_users(session)
    session.commit()
    session.expire_all()
    assert session.scalar(select(User).where(User.username == "clerk")).active is False


def test_csrf_required_for_staff_posts(session, client):
    import_rows(session, [row(1)])
    login(client, "facilitator")
    resp = client.post(f"/staff/cases/{_case(session).id}/status", data={"action": "referred"})
    assert resp.status_code == 403


def test_judge_cannot_change_anything(session, client):
    import_rows(session, [row(1)])
    csrf = login(client, "judge")
    resp = client.post(
        f"/staff/cases/{_case(session).id}/calls",
        data={"channel": "phone", "outcome": "reached", "csrf_token": csrf},
    )
    assert resp.status_code == 403


def test_call_log_records_attempt_and_marks_invited(session, client):
    import_rows(session, [row(1)])
    csrf = login(client, "facilitator")
    case = _case(session)
    resp = client.post(
        f"/staff/cases/{case.id}/calls",
        headers={"HX-Request": "true", "X-CSRF-Token": csrf},
        data={
            "channel": "phone",
            "outcome": "voicemail",
            "notes": "Left message",
            "next_action": "Call back Friday",
        },
    )
    assert resp.status_code == 200 and "Left message" in resp.text
    assert _case(session).working_status == INVITED
    call = session.scalar(select(CallLog))
    assert call.outcome == "voicemail" and call.user_id is not None
    assert "Call back Friday" in client.get("/staff/queue").text  # next action in the queue


def test_referred_status_then_feed_override_flag(session, client):
    import_rows(session, [row(1)])
    csrf = login(client, "facilitator")
    client.post(
        f"/staff/cases/{_case(session).id}/status", data={"action": "referred", "csrf_token": csrf}
    )
    assert _case(session).working_status == "Referred"
    import_rows(
        session,
        [
            row(
                1,
                latest_event="dismissed",
                disposition_type="dismissed_on_payment",
                disposition_date="2026-03-15",
            )
        ],
    )
    flag = session.scalar(
        select(ReconciliationFlag).where(ReconciliationFlag.kind == "feed_override")
    )
    assert flag is not None and "Referred" in flag.message


def test_both_agreed_to_diversion_shows_checklist_and_sends_nothing(session, client):
    import_rows(session, [row(1)])
    csrf = login(client, "facilitator")
    resp = client.post(
        f"/staff/cases/{_case(session).id}/diversion", headers={"X-CSRF-Token": csrf}
    )
    assert resp.status_code == 200
    assert "Odyssey entries to make" in resp.text and "Draft case management order" in resp.text
    assert "April 15, 2026" in resp.text and "May 15, 2026" in resp.text  # +30 / +60 days
    assert "DRAFT" in resp.text and "Nothing was sent" in resp.text
    case = _case(session)
    assert case.diversion_agreed_at is not None
    assert case.working_status != "In diversion"  # only the official feed can set that


def test_unconfirmed_diversion_is_flagged_on_import(session):
    import_rows(session, [row(1)])
    case = _case(session)
    case.diversion_agreed_at = datetime(2026, 3, 1, 10, 0)
    session.commit()
    run = import_rows(session, [row(1)])
    assert run.reconciliation_flags == 1
    assert session.scalar(select(ReconciliationFlag)).kind == "diversion_unconfirmed"


def test_web_upload_shows_rejections(session, client):
    csrf = login(client, "admin")
    data = csv_bytes([row(1), row(2, case_type="SC")])
    resp = client.post(
        "/admin/uploads/new",
        data={"csrf_token": csrf},
        files={"file": ("day.csv", data, "text/csv")},
    )
    assert resp.status_code == 200
    assert "case_type is &#39;SC&#39;, expected &#39;EV&#39;" in resp.text
    assert session.scalar(select(AuditLog).where(AuditLog.action == "upload")) is not None


def test_review_queue_attach_verifies_submission(session, client):
    import_rows(session, [row(1)])
    client.post(
        "/find",
        data={
            **tenant_form(),
            "role": "tenant",
            "case_number": "97K01-2603-EV-000001",
            "last_name": "Nobody",
        },
    )
    csrf = login(client, "facilitator")
    sub = session.scalar(select(FallbackSubmission))
    assert "Nobody" in client.get("/staff/review").text
    party = next(p for p in _case(session).parties if p.role == TENANT)
    client.post(
        f"/staff/review/{sub.id}",
        data={"action": "attach", "party_id": party.id, "csrf_token": csrf},
    )
    session.expire_all()
    assert session.get(FallbackSubmission, sub.id).status == "attached"
    assert _case(session).working_status == "Partial response"


def test_qr_and_letter(session, client):
    import_rows(session, [row(1)])
    login(client, "facilitator")
    party = next(p for p in _case(session).parties if p.role == TENANT)
    png = client.get(f"/staff/parties/{party.id}/qr.png")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    letter = client.get(f"/staff/parties/{party.id}/letter").text
    assert party.token in letter and "The other party cannot." in letter


def test_continuance_resorts_queue_in_web_view(session, client):
    import_rows(
        session,
        [row(1, hearing_datetime="2026-03-18T09:00"), row(2, hearing_datetime="2026-03-20T09:00")],
    )
    login(client, "judge")
    text = client.get("/staff/queue").text
    assert text.index("EV-000001") < text.index("EV-000002")
    import_rows(
        session,
        [
            row(1, hearing_datetime="2026-04-08T09:00", latest_event="continued"),
            row(2, hearing_datetime="2026-03-20T09:00"),
        ],
    )
    text = client.get("/staff/queue").text
    assert text.index("EV-000002") < text.index("EV-000001")


def test_admin_pages_render_and_are_admin_only(session, client):
    import_rows(session, [row(1)])
    login(client, "admin")
    for url in (
        "/admin/ml",
        "/admin/uploads",
        "/admin/retrain",
        "/admin/training-log",
        "/admin/audit",
        "/admin/reports",
    ):
        assert client.get(url).status_code == 200, url
    for gone in ("/admin/import", "/admin/policies", "/admin/users"):
        assert client.get(gone).status_code == 404, gone
    for role in ("facilitator", "judge"):
        login(client, role)
        assert client.get("/admin/ml").status_code == 403, role


def test_denied_restricted_view_is_logged(session, client):
    import_rows(session, [row(1, sealed_flag="true")])
    login(client, "judge")
    assert client.get(f"/staff/cases/{_case(session).id}").status_code == 404
    assert session.scalar(select(AuditLog).where(AuditLog.action == "view_denied")) is not None


def test_queue_filter_returns_htmx_partial(session, client):
    import_rows(session, [row(1), row(2)])
    login(client, "judge")
    case = _case(session, 2)
    case.invited_at = datetime(2026, 3, 10, 10, 0)
    refresh_status(session, case, source="staff")
    session.commit()
    text = client.get("/staff/queue?status=Invited", headers={"HX-Request": "true"}).text
    assert "EV-000002" in text and "EV-000001" not in text and "<html" not in text


def test_no_demo_files_on_the_upload_page(session, client):
    from core.settings import get_settings

    demo = get_settings().demo_dir
    demo.mkdir(parents=True, exist_ok=True)
    (demo / "day1.csv").write_bytes(csv_bytes([row(1), row(2)]))
    csrf = login(client, "admin")
    assert "day1.csv" not in client.get("/admin/uploads").text
    resp = client.post("/admin/import/demo/day1.csv", data={"csrf_token": csrf})
    assert resp.status_code == 404


def test_sqlite_waits_for_locks_30_seconds_by_default(monkeypatch):
    from core.db import get_engine, reset_engine
    from core.settings import reset_settings

    monkeypatch.delenv("SQLITE_BUSY_TIMEOUT", raising=False)
    reset_settings()
    reset_engine()
    with get_engine().connect() as conn:
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30_000


def test_import_while_database_locked_shows_retry_message(client, monkeypatch):
    """Live-site failure: another connection held SQLite's write lock past the timeout and the
    import crashed with a 500. Now nothing is saved and the admin is told to try again."""
    import sqlite3

    from sqlalchemy import func

    from core.db import new_session, reset_engine
    from core.models import ImportRun
    from core.settings import get_settings, reset_settings

    data = csv_bytes([row(1), row(2)])
    csrf = login(client, "admin")
    monkeypatch.setenv("SQLITE_BUSY_TIMEOUT", "0.2")
    reset_settings()
    reset_engine()

    blocker = sqlite3.connect(get_settings().database_url.removeprefix("sqlite:///"))
    blocker.execute("BEGIN IMMEDIATE")  # hold the write lock
    try:
        resp = client.post(
            "/admin/uploads/new",
            data={"csrf_token": csrf},
            files={"file": ("day1.csv", data, "text/csv")},
        )
    finally:
        blocker.rollback()
        blocker.close()
    assert resp.status_code == 503
    assert "nothing was imported" in resp.text
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(ImportRun)) == 0

    resp = client.post(
        "/admin/uploads/new",
        data={"csrf_token": csrf},
        files={"file": ("day1.csv", data, "text/csv")},
    )
    assert resp.status_code == 200 and "2</strong> new cases" in resp.text
