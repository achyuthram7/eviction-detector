"""Demo guide (config/app.yaml: demo_guide): home steps, sign-ins on the sign-in page, trial
cases on "Find your case", and one switch that turns all three off."""

import re

from sqlalchemy import select

from core.db import session_scope
from core.models import Case
from core.settings import reset_settings
from core.users import DEMO_USERS, create_demo_users
from tests.factories import import_rows, row, tenant_form

PASSWORDS = {username: password for username, _d, _r, password in DEMO_USERS}


def _shown_logins(page: str) -> dict[str, str]:
    rows = re.findall(
        r"<code>([^<]+)</code></td><td data-label=\"Password\"><code>([^<]+)</code>", page
    )
    return dict(rows)


def test_home_has_steps_but_no_passwords(client):
    page = client.get("/").text
    assert "Try the prototype" in page and "Links &amp; letters" in page
    for password in PASSWORDS.values():
        assert password not in page
    assert 'href="/login"' in page  # points to the sign-in page for the sign-ins


def test_sign_in_page_lists_active_roles_and_their_passwords_work(client):
    with session_scope() as s:
        create_demo_users(s)
    page = client.get("/login").text
    shown = _shown_logins(page)
    assert shown == {"judge": PASSWORDS["judge"], "admin": PASSWORDS["admin"]}
    for username, password in shown.items():
        resp = client.post("/login", data={"username": username, "password": password})
        assert resp.status_code == 200, username
        client.post("/logout")


def test_paused_roles_are_left_out(client, monkeypatch):
    monkeypatch.setenv("ACTIVE_STAFF_ROLES", "judge")
    reset_settings()
    assert _shown_logins(client.get("/login").text) == {"judge": PASSWORDS["judge"]}
    home = client.get("/").text
    assert "sign in as the judge" in home and "sign in as the admin" not in home


def test_trial_cases_on_find_page_match_their_tenants(session, client):
    import_rows(
        session,
        [
            row(1, hearing_datetime="2026-03-25T09:00"),
            row(2, hearing_datetime="2026-03-26T09:00", defendant_names="Bo Lee; Al Kim"),
            row(3, hearing_datetime="2026-03-10T09:00"),  # hearing already passed
        ],
    )
    page = client.get("/find").text
    case_box = page.split('id="f-case_number"')[1].split(">")[0]
    assert "Trial cases for testing" in page and "placeholder" not in case_box  # no sample number
    assert "97K01-2603-EV-000001" in page and "Tester1" in page and "Testing Rentals LLC" in page
    assert "97K01-2603-EV-000002" not in page  # two tenants: left out
    assert "97K01-2603-EV-000003" not in page  # past hearing: left out
    client.post(
        "/find",
        data={
            **tenant_form(),
            "role": "tenant",
            "case_number": "97K01-2603-EV-000001",
            "last_name": "Tester1",
        },
    )
    session.expire_all()
    case = session.scalar(select(Case).where(Case.case_number == "97K01-2603-EV-000001"))
    assert case.working_status == "Partial response"  # the listed last name matched
    assert "97K01-2603-EV-000001" not in client.get("/find").text  # answered: off the list


def test_one_switch_turns_the_whole_guide_off(session, client, monkeypatch):
    import_rows(session, [row(1, hearing_datetime="2026-03-25T09:00")])
    monkeypatch.setenv("DEMO_GUIDE", "false")
    reset_settings()
    assert "Try the prototype" not in client.get("/").text
    login_page = client.get("/login").text
    assert _shown_logins(login_page) == {} and "listed in the README" in login_page
    for password in PASSWORDS.values():
        assert password not in login_page
    find = client.get("/find").text
    assert "Trial cases" not in find and "97K01-2603-EV-000001" not in find
