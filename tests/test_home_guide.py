"""Home page "Try the prototype" guide: demo sign-ins for active roles only, and an off switch."""

import re

from core.db import session_scope
from core.settings import reset_settings
from core.users import DEMO_USERS, create_demo_users

PASSWORDS = {username: password for username, _d, _r, password in DEMO_USERS}


def _shown_logins(page: str) -> dict[str, str]:
    rows = re.findall(
        r"<code>([^<]+)</code></td><td data-label=\"Password\"><code>([^<]+)</code>", page
    )
    return dict(rows)


def test_guide_lists_active_roles_and_their_passwords_sign_in(client, monkeypatch):
    monkeypatch.setenv("ACTIVE_STAFF_ROLES", "judge,admin")
    reset_settings()
    with session_scope() as s:
        create_demo_users(s)
    page = client.get("/").text
    assert "Try the prototype" in page
    shown = _shown_logins(page)
    assert shown == {"judge": PASSWORDS["judge"], "admin": PASSWORDS["admin"]}
    assert PASSWORDS["facilitator"] not in page  # paused roles are not offered
    for username, password in shown.items():
        resp = client.post("/login", data={"username": username, "password": password})
        assert resp.status_code == 200, username
        client.post("/logout")


def test_steps_follow_the_active_roles(client, monkeypatch):
    monkeypatch.setenv("ACTIVE_STAFF_ROLES", "judge")
    reset_settings()
    page = client.get("/").text
    assert "sign in as the judge" in page
    assert "sign in as the admin" not in page
    assert PASSWORDS["admin"] not in page


def test_guide_can_be_switched_off(client, monkeypatch):
    monkeypatch.setenv("DEMO_GUIDE_ON_HOME", "false")
    reset_settings()
    page = client.get("/").text
    assert "Try the prototype" not in page
    for password in PASSWORDS.values():
        assert password not in page
    assert 'href="/find"' in page  # the normal home page is unchanged
    assert "listed in the README" in client.get("/login").text


def test_sign_in_page_points_to_the_guide(client):
    assert 'listed on the <a href="/">home page</a>' in client.get("/login").text
