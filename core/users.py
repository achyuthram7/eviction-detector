"""Demo staff accounts (synthetic). Passwords are shown on the sign-in page and in the README on
purpose (config/app.yaml: demo_guide)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.constants import ADMIN, JUDGE, ROLES
from core.models import User
from core.security import hash_password

DEMO_USERS = (
    ("judge", "Demo Judge", JUDGE, "judge-demo"),
    ("admin", "Demo Admin", ADMIN, "admin-demo"),
)


def create_demo_users(session: Session) -> list[User]:
    users = []
    for username, display, role, password in DEMO_USERS:
        user = session.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(
                username=username,
                display_name=display,
                role=role,
                password_hash=hash_password(password),
            )
            session.add(user)
        users.append(user)
    # Accounts for roles that no longer exist (the old clerk and facilitator) are switched off.
    for user in session.scalars(select(User).where(User.role.not_in(ROLES))):
        user.active = False
    session.flush()
    return users
