"""Answers sent through "Find your case" reach the case page, demo dates stay current, and
a phone number is needed once texts or calls are OK."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime

from sqlalchemy import func, select

from core import demo_dates
from core.constants import TENANT
from core.importer import import_csv
from core.intake import parse_tenant_form
from core.models import AuditLog, Case, FallbackSubmission, TenantResponse
from core.settings import get_settings, reset_settings
from tests.factories import csv_bytes, import_rows, landlord_form, login, row, tenant_form

CASE = "97K01-2603-EV-000001"


def _find(client, role="tenant", last_name="Tester1", **answers):
    form = tenant_form(**answers) if role == "tenant" else landlord_form(**answers)
    return client.post(
        "/find", data={**form, "role": role, "case_number": CASE, "last_name": last_name}
    )


def _case(session) -> Case:
    session.expire_all()
    return session.scalar(select(Case).where(Case.case_number == CASE))


# --- "Find your case" answers reach the case --------------------------------------------------


def test_second_find_your_case_submission_updates_the_first(session, client):
    import_rows(session, [row(1)])
    _find(client, pay_30d="100")
    _find(client, pay_30d="250")
    session.expire_all()
    resp = session.scalar(select(TenantResponse))
    assert resp.pay_30d == 250.0 and resp.source == "fallback" and resp.revision == 2


def test_link_answers_still_win_over_find_your_case(session, client):
    import_rows(session, [row(1)])
    tenant = next(p for p in _case(session).parties if p.role == TENANT)
    client.post(f"/r/{tenant.token}", data=tenant_form(pay_30d="900"))
    _find(client, pay_30d="5")
    session.expire_all()
    assert session.scalar(select(TenantResponse)).pay_30d == 900.0


def test_answers_not_on_the_case_show_on_the_judges_case_page(session, client):
    import_rows(session, [row(1)])
    tenant = next(p for p in _case(session).parties if p.role == TENANT)
    client.post(f"/r/{tenant.token}", data=tenant_form(pay_30d="900"))
    _find(client, pay_30d="5")  # kept aside: the tenant answered through the link
    _find(client, role="landlord", last_name="Rentals", min_to_dismiss="1234")  # waits for review
    _find(client, last_name="Nobody", pay_30d="7")  # name doesn't match
    assert session.scalar(select(func.count()).select_from(FallbackSubmission)) == 3

    login(client, "judge")
    html = client.get(f"/staff/cases/{_case(session).id}").text
    assert 'Answers sent through "Find your case" that aren\'t on this case' in html
    assert "already answered through their link" in html
    assert "count toward the score; answers sent through the" in html
    assert "didn&#39;t match a tenant on this case" in html
    assert "$1,234" in html and "$5" in html and "$7" in html
    assert "review queue" not in html  # the judge can't act on them


def test_attached_answers_are_not_listed_twice(session, client):
    import_rows(session, [row(1)])
    _find(client, pay_30d="100")
    login(client, "judge")
    html = client.get(f"/staff/cases/{_case(session).id}").text
    assert "that aren't on this case" not in html and "(unverified)" in html


# --- demo dates stay current ------------------------------------------------------------------


def _demo_world(session):
    """A case imported from day1.csv, with the demo files that name the anchor day."""
    import_rows(session, [row(1)])
    demo = get_settings().demo_dir
    demo.mkdir(parents=True, exist_ok=True)
    (demo / "day1.csv").write_bytes(csv_bytes([row(1)]))
    anchor = {"anchor_date": "2026-03-16", "day1_export_date": "2026-03-15", "demo": CASE}
    (demo / "demo_cases.json").write_text(json.dumps(anchor))
    return demo


def test_roll_forward_moves_every_demo_date_but_not_the_audit_log(session):
    demo = _demo_world(session)
    case = _case(session)
    before = (case.filing_date, case.hearing_datetime, case.created_at)
    session.add(AuditLog(at=datetime(2026, 3, 16, 9, 0), action="test", restricted=False))
    session.commit()

    assert demo_dates.roll_forward(date(2026, 3, 26)) == 10
    case = _case(session)
    assert case.filing_date == date(2026, 3, 12)  # was 2026-03-02
    assert case.hearing_datetime == datetime(2026, 4, 9, 9, 0)  # time of day kept
    assert case.created_at == before[2].replace(day=before[2].day + 10)
    assert session.scalar(select(AuditLog.at).where(AuditLog.action == "test")) == datetime(
        2026, 3, 16, 9, 0
    )

    # The committed demo files keep their generated dates; the move is recorded beside them.
    assert json.loads((demo / "demo_cases.json").read_text())["anchor_date"] == "2026-03-16"
    with open(demo / "day1.csv", newline="", encoding="utf-8") as fh:
        assert next(csv.DictReader(fh))["filing_date"] == "2026-03-02"
    state = json.loads((get_settings().data_dir / ".demo_dates.json").read_text())
    assert state == {"anchor_date": "2026-03-16", "moved_to": "2026-03-26"}
    assert demo_dates.current_anchor() == date(2026, 3, 26) and demo_dates.offset_days() == 10

    # Imported from the Import page, a demo file is moved to match: unchanged rows stay unchanged.
    moved = next(
        csv.DictReader(io.StringIO(demo_dates.export_for_import(demo / "day1.csv").decode()))
    )
    assert moved["filing_date"] == "2026-03-12" and moved["hearing_datetime"] == "2026-04-09T09:00"
    assert moved["case_number"] == CASE and moved["phone"] == "317-555-0101"
    run = import_csv(session, demo_dates.export_for_import(demo / "day1.csv"), filename="day1.csv")
    session.commit()
    assert run.unchanged == 1 and run.updated == 0

    assert demo_dates.roll_forward(date(2026, 3, 26)) == 0  # already current
    assert demo_dates.roll_forward(date(2026, 3, 30)) == 4  # a later day moves only the gap
    assert _case(session).filing_date == date(2026, 3, 16)
    run = import_csv(session, demo_dates.export_for_import(demo / "day1.csv"), filename="day1b.csv")
    session.commit()
    assert run.unchanged == 1 and run.updated == 0


def test_a_fresh_seed_forgets_earlier_moves(session):
    _demo_world(session)
    demo_dates.roll_forward(date(2026, 3, 26))
    demo = get_settings().demo_dir
    (demo / "demo_cases.json").write_text(json.dumps({"anchor_date": "2026-03-20"}))  # reseeded
    assert demo_dates.current_anchor() == date(2026, 3, 20)  # old record no longer applies


def test_roll_forward_needs_demo_data_and_the_switch(session, monkeypatch):
    import_rows(session, [row(1)])
    assert demo_dates.roll_forward(date(2026, 3, 26)) == 0  # no demo files: real data, untouched
    _demo_world(session)
    demo_dates.reset_check()
    assert demo_dates.keep_current() == 0  # switched off in tests (conftest)
    assert _case(session).filing_date == date(2026, 3, 2)


def test_app_moves_demo_dates_on_the_first_request_of_the_day(session, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    _demo_world(session)
    monkeypatch.setenv("DEMO_KEEP_DATES_CURRENT", "true")
    monkeypatch.setenv("APP_TODAY", "2026-03-20")
    reset_settings()
    demo_dates.reset_check()
    with TestClient(create_app()) as c:
        assert c.get("/").status_code == 200
        assert _case(session).filing_date == date(2026, 3, 6)  # moved 4 days
        c.get("/find")
        assert _case(session).filing_date == date(2026, 3, 6)  # once a day only
    demo_dates.reset_check()


# --- phone number for texts or calls ----------------------------------------------------------


def test_phone_needed_only_when_texts_or_calls_are_ok():
    assert parse_tenant_form(tenant_form(contact_phone="")).errors == {
        "contact_phone": "err_phone_needed"
    }
    calls_only = tenant_form(consent_call="on", contact_phone="")
    calls_only.pop("consent_text")
    assert "contact_phone" in parse_tenant_form(calls_only).errors
    no_contact = tenant_form(contact_phone="")
    no_contact.pop("consent_text")
    assert parse_tenant_form(no_contact).ok


def test_phone_field_turns_required_in_the_browser(session, client):
    import_rows(session, [row(1)])
    tenant = next(p for p in _case(session).parties if p.role == TENANT)
    html = client.get(f"/r/{tenant.token}").text
    assert re.search(r'name="contact_phone"[^>]*type="tel"', html)
    assert 'data-required-when="consent_text,consent_call"' in html
    assert "needed if texts or calls are OK" in html
    resp = client.post(f"/r/{tenant.token}", data=tenant_form(contact_phone=""))
    assert resp.status_code == 422
    assert "Please add a phone number, or untick texts and calls." in resp.text


def test_yes_and_no_are_translated_and_capitalized():
    """Bare yes/no keys in YAML were read as true/false, so the forms showed "yes" and "no"."""
    from app.i18n import translator

    assert translator("en")("yes") == "Yes" and translator("en")("no") == "No"
    assert translator("es")("yes") == "Sí"


def test_landlord_reason_counts_come_from_cases_closed_before_filing(session, simple_model):
    from core.models import CaseScore

    simple_model()
    closed = [
        row(
            100 + i,
            filing_date="2025-11-03",
            latest_event="dismissed" if i < 4 else "default_judgment",
            disposition_type="dismissed_on_payment" if i < 4 else "default_judgment",
            disposition_date="2026-01-15",
        )
        for i in range(6)
    ]
    import_rows(session, [*closed, row(1)])  # row 1: an open case from the same landlord
    session.expire_all()
    score = session.scalar(
        select(CaseScore).where(CaseScore.case_id == _case(session).id, CaseScore.is_current)
    )
    assert score.features["base"]["landlord_n"] == 6
    assert score.features["base"]["landlord_settled"] == 4
    assert any("resolved 4 of 6 past cases" in r for r in score.reasons)
