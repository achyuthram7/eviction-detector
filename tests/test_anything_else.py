"""The optional "Anything else?" question: saved, shown to the party and to staff, never scored."""

from __future__ import annotations

from sqlalchemy import select, text

from core.constants import LANDLORD, TENANT
from core.intake import parse_landlord_form, parse_policy_form, parse_tenant_form
from core.models import Case, CaseScore, LandlordResponse, TenantResponse
from tests.factories import import_rows, landlord_form, login, row, tenant_form

NOTE = "I start a new job on the 15th and can pay more after that."


def _case(session) -> Case:
    session.expire_all()
    return session.scalar(select(Case).where(Case.case_number == "97K01-2603-EV-000001"))


def _token(session, role=TENANT) -> str:
    return next(p for p in _case(session).parties if p.role == role).token


def test_text_is_optional_trimmed_and_capped():
    assert parse_tenant_form(tenant_form()).values["anything_else"] is None
    res = parse_tenant_form(tenant_form(anything_else=f"  {NOTE}  "))
    assert res.ok and res.values["anything_else"] == NOTE
    assert (
        len(parse_tenant_form(tenant_form(anything_else="x" * 900)).values["anything_else"]) == 500
    )
    assert (
        parse_landlord_form(landlord_form(anything_else="Tenant called me.")).values[
            "anything_else"
        ]
        == "Tenant called me."
    )
    assert "anything_else" not in parse_policy_form({}).values  # standing policies don't ask it


def test_saved_and_shown_to_the_party_and_the_judge(session, client):
    import_rows(session, [row(1)])
    resp = client.post(f"/r/{_token(session)}", data=tenant_form(anything_else=NOTE))
    assert resp.status_code == 200 and NOTE in resp.text  # the party's own answers page
    client.post(
        f"/r/{_token(session, LANDLORD)}", data=landlord_form(anything_else="Open to a plan.")
    )
    session.expire_all()
    assert session.scalar(select(TenantResponse)).anything_else == NOTE
    assert session.scalar(select(LandlordResponse)).anything_else == "Open to a plan."

    login(client, "judge")
    html = client.get(f"/staff/cases/{_case(session).id}").text
    assert NOTE in html and "Open to a plan." in html
    assert "don&#39;t change the score" in html or "don't change the score" in html


def test_the_text_never_changes_the_score(session, client, simple_model):
    simple_model()
    import_rows(session, [row(1)])
    token = _token(session)

    def current_score() -> tuple[float, list[str]]:
        session.expire_all()
        s = session.scalar(
            select(CaseScore).where(CaseScore.case_id == _case(session).id, CaseScore.is_current)
        )
        return s.final_prob, s.reasons

    client.post(f"/r/{token}", data=tenant_form())
    without = current_score()
    client.post(f"/r/{token}", data=tenant_form(anything_else=NOTE))
    assert current_score() == without


def test_form_markup_has_a_hint_and_unique_ids(session, client):
    import_rows(session, [row(1)])
    html = client.get(f"/r/{_token(session)}").text
    assert 'name="anything_else"' in html and 'maxlength="500"' in html
    assert "Please don&#39;t include passwords, ID numbers or bank details." in html
    find = client.get("/find").text  # both question sets are on this page
    assert find.count('id="f-anything_else"') == 1 and find.count('id="f-ll-anything_else"') == 1
    assert "Algo más" in client.get("/find?lang=es").text


def test_policy_form_does_not_ask_it(session, client):
    from core.models import Plaintiff
    from core.parties import ensure_portfolio_token
    from tests.factories import PLAINTIFF

    import_rows(session, [row(1)])
    token = ensure_portfolio_token(session, session.get(Plaintiff, PLAINTIFF))
    session.commit()
    assert 'name="anything_else"' not in client.get(f"/policy/{token}").text


def test_an_older_database_gets_the_new_column(session):
    from core.db import get_engine, upgrade_schema

    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE tenant_responses DROP COLUMN anything_else"))
    assert upgrade_schema() == ["tenant_responses.anything_else"]
    assert upgrade_schema() == []  # nothing left to add
