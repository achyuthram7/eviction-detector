"""Admin Links & letters: party links, QR codes and printable letters; instruction boxes."""

from sqlalchemy import select

from core.constants import LANDLORD, TENANT
from core.models import AuditLog, Case
from tests.factories import import_rows, login, row, tenant_form


def _parties(session, n=1):
    session.expire_all()
    case = session.scalar(select(Case).where(Case.case_number == f"97K01-2603-EV-{n:06d}"))
    tenant = next(p for p in case.parties if p.role == TENANT)
    landlord = next(p for p in case.parties if p.role == LANDLORD)
    return case, tenant, landlord


def test_letters_page_lists_needs_outreach_parties_with_links(session, client, simple_model):
    simple_model()
    import_rows(session, [row(1), row(2), row(3, hearing_datetime="2026-03-12T09:00")])
    _case, tenant, landlord = _parties(session, 1)
    client.post(f"/r/{_parties(session, 2)[1].token}", data=tenant_form())  # case 2 answered
    login(client, "admin")
    page = client.get("/admin/letters").text
    assert "97K01-2603-EV-000001" in page and "97K01-2603-EV-000002" not in page
    assert "97K01-2603-EV-000003" not in page  # hearing already passed: too late to mail
    assert f"/r/{tenant.token}" in page and f"/r/{landlord.token}" in page
    assert "1 Test St Apt 3, Faketown, IN 46000" in page
    everything = client.get("/admin/letters?show=open").text
    assert "97K01-2603-EV-000002" in everything


def test_print_selected_letters_one_per_page_with_address_and_log(session, client):
    import_rows(session, [row(1)])
    _case, tenant, landlord = _parties(session)
    login(client, "admin")
    resp = client.get(f"/admin/letters/print?party={tenant.id}&party={landlord.id}")
    assert resp.status_code == 200
    page = resp.text
    assert page.count('class="panel letter"') == 2
    assert tenant.token in page and landlord.token in page
    assert "1 Test St Apt 3<br>Faketown, IN 46000" in page  # window-envelope address block
    assert "The other party cannot." in page
    logged = session.scalars(select(AuditLog).where(AuditLog.action == "print_letter")).all()
    assert {e.details["party_id"] for e in logged} == {tenant.id, landlord.id}
    listing = client.get("/admin/letters?show=open").text
    assert listing.count("—</td>\n        </tr>") == 0  # both now show a "Last printed" time
    assert client.get("/admin/letters/print").status_code == 400  # nothing ticked


def test_qr_code_and_single_letter(session, client):
    import_rows(session, [row(1)])
    _case, tenant, _landlord = _parties(session)
    login(client, "admin")
    png = client.get(f"/admin/parties/{tenant.id}/qr.png")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert tenant.token in client.get(f"/admin/parties/{tenant.id}/letter").text


def test_only_the_admin_gets_links_and_letters(session, client):
    import_rows(session, [row(1)])
    _case, tenant, _landlord = _parties(session)
    for url in ("/admin/letters", f"/admin/parties/{tenant.id}/qr.png"):
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"].startswith("/login"), url
    login(client, "judge")
    for url in (
        "/admin/letters",
        f"/admin/parties/{tenant.id}/qr.png",
        f"/admin/parties/{tenant.id}/letter",
        f"/admin/letters/print?party={tenant.id}",
    ):
        assert client.get(url).status_code == 403, url
    for old in (f"/staff/parties/{tenant.id}/qr.png", f"/staff/parties/{tenant.id}/letter"):
        assert client.get(old).status_code == 404, old
    case_page = client.get(f"/staff/cases/{tenant.case_id}").text
    assert tenant.token not in case_page  # the judge never sees party links


def test_every_page_has_an_instruction_box(session, client):
    import_rows(session, [row(1)])
    _case, tenant, _landlord = _parties(session)
    public = ["/", "/login", "/find", f"/r/{tenant.token}", "/r/unknown-token"]
    for url in public:
        assert 'class="help-box"' in client.get(url).text, url
    assert "Cómo usar esta página" in client.get("/find?lang=es").text
    client.post(f"/r/{tenant.token}", data=tenant_form())
    assert 'class="help-box"' in client.get(f"/r/{tenant.token}/done").text
    login(client, "judge")
    for url in ("/staff/queue", f"/staff/cases/{tenant.case_id}"):
        assert 'class="help-box"' in client.get(url).text, url
    login(client, "admin")
    for url in (
        "/admin/ml",
        "/admin/uploads",
        "/admin/retrain",
        "/admin/training-log",
        "/admin/letters",
        "/admin/audit",
        "/admin/reports",
        f"/admin/parties/{tenant.id}/letter",
    ):
        assert 'class="help-box"' in client.get(url).text, url
