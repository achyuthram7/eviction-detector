"""Admin: uploads, ML dashboard, retraining with champion-vs-challenger check and approval,
training log. Judge: score history and queue sorting. Find your case: format checks."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from core import training
from core.constants import TENANT
from core.importer import import_csv
from core.models import Case, CaseScore, ImportRun, TrainingRun, User
from core.settings import get_settings
from tests.factories import csv_bytes, import_rows, login, row, tenant_form

SETTLERS = ("p1aaaaaaaaaaaaaa", "p2aaaaaaaaaaaaaa", "p3aaaaaaaaaaaaaa")
OTHERS = ("p4aaaaaaaaaaaaaa", "p5aaaaaaaaaaaaaa", "p6aaaaaaaaaaaaaa")


def _closed_rows(n: int = 300, start: int = 1000) -> list[dict]:
    """Closed cases filed daily; landlords p1-p3 always settle, p4-p6 never (a clear signal)."""
    rows = []
    for i in range(n):
        filed = date(2024, 1, 1) + timedelta(days=i)
        plaintiff = (SETTLERS + OTHERS)[i % 6]
        settled = plaintiff in SETTLERS
        rows.append(
            row(
                start + i,
                filing_date=filed.isoformat(),
                hearing_datetime=f"{filed + timedelta(days=28)}T09:00",
                plaintiff_id=plaintiff,
                latest_event="dismissed" if settled else "default_judgment",
                latest_event_date=(filed + timedelta(days=40)).isoformat(),
                disposition_type="dismissed_on_payment" if settled else "default_judgment",
                disposition_date=(filed + timedelta(days=40)).isoformat(),
            )
        )
    return rows


def _open_rows() -> list[dict]:
    return [row(1, plaintiff_id=SETTLERS[0]), row(2, plaintiff_id=OTHERS[0])]


@pytest.fixture
def history(session):
    run = import_csv(session, csv_bytes(_closed_rows()), filename="closed.csv", kind="closed")
    import_csv(session, csv_bytes(_open_rows()), filename="new.csv", kind="new")
    session.commit()
    return run


@pytest.fixture
def inline_jobs(monkeypatch):
    """Run the background jobs immediately so tests can check their results."""
    monkeypatch.setattr(training, "_background", lambda fn, *args: fn(*args))


def _admin_id(session) -> int:
    return session.scalar(select(User.id).where(User.username == "admin"))


# --- uploads ----------------------------------------------------------------------------------


def test_each_upload_only_takes_its_own_kind_of_case(session):
    closed_row = _closed_rows(1)[0]
    run = import_csv(session, csv_bytes([closed_row, row(5)]), filename="c.csv", kind="closed")
    assert (run.kind, run.inserted, run.rejected) == ("closed", 1, 1)
    assert "still open" in run.rejections[0].reasons[0]
    run = import_csv(session, csv_bytes([row(6), _closed_rows(1, 2000)[0]]), kind="new")
    assert (run.kind, run.inserted, run.rejected) == ("new", 1, 1)
    assert "already has an outcome" in run.rejections[0].reasons[0]


def test_upload_page_shows_when_each_upload_is_due(session, client):
    csrf = login(client, "admin")
    page = client.get("/admin/uploads").text
    assert page.count("No upload yet.") == 2
    client.post(
        "/admin/uploads/closed",
        data={"csrf_token": csrf},
        files={"file": ("closed.csv", csv_bytes(_closed_rows(3)), "text/csv")},
    )
    page = client.get("/admin/uploads").text
    assert "Up to date. Next upload due" in page and "No upload yet." in page
    run = session.scalar(select(ImportRun).where(ImportRun.kind == "closed"))
    run.imported_at -= timedelta(days=20)
    session.commit()
    assert "Due: the last upload was 20 days ago." in client.get("/admin/uploads").text


def test_upload_report_points_to_the_next_step_not_the_call_queue(session, client):
    csrf = login(client, "admin")  # the admin has no call queue, so never send them there
    closed = client.post(
        "/admin/uploads/closed",
        data={"csrf_token": csrf},
        files={"file": ("closed.csv", csv_bytes(_closed_rows(3)), "text/csv")},
    ).text
    assert "Upload report: closed.csv" in closed and "/staff/queue" not in closed
    assert "Retrain the model</a>" in closed and "Open Links &amp; letters" not in closed
    new = client.post(
        "/admin/uploads/new",
        data={"csrf_token": csrf},
        files={"file": ("new.csv", csv_bytes([row(1)]), "text/csv")},
    ).text
    assert "Upload report: new.csv" in new and "/staff/queue" not in new
    assert "Open Links &amp; letters</a>" in new and "Retrain the model</a>" not in new
    seeded = import_csv(session, csv_bytes([row(2)]), filename="seed.csv")  # no kind: no button
    session.commit()
    page = client.get(f"/admin/imports/{seeded.id}").text
    assert "Upload report: seed.csv" in page and "/staff/queue" not in page
    assert "Retrain the model</a>" not in page and "Open Links &amp; letters</a>" not in page


# --- audit log --------------------------------------------------------------------------------


def test_audit_log_case_links_open_that_cases_entries(session, client):
    import_rows(session, [row(1), row(2)])
    first, second = "97K01-2603-EV-000001", "97K01-2603-EV-000002"
    ids = {n: session.scalar(select(Case.id).where(Case.case_number == n)) for n in (first, second)}
    login(client, "judge")
    for case_id in ids.values():
        client.get(f"/staff/cases/{case_id}")
    login(client, "admin")  # the admin can't open case pages, so the links stay on the audit log
    page = client.get("/admin/audit").text
    assert f'href="/admin/audit?case_id={ids[first]}"' in page and "/staff/cases/" not in page
    one = client.get(f"/admin/audit?case_id={ids[first]}").text
    assert f"Showing entries for case <strong>{first}</strong>" in one
    assert "view case" in one and second not in one


# --- retraining -------------------------------------------------------------------------------


def test_retrain_compare_approve_then_a_same_model_fails_the_check(session, history, inline_jobs):
    from core.scoring_service import load_model

    assert load_model() is None  # nothing trained yet in this test database
    first = training.start_training(None)
    session.expire_all()
    run = session.get(TrainingRun, first)
    assert run.status == "pending" and run.passes, (run.status, run.verdict, run.error)
    assert run.challenger_metrics["recall"] >= 0.92
    assert training.version_path(run.challenger_version).exists()

    training.approve(first, None)
    session.expire_all()
    assert session.get(TrainingRun, first).status == "approved"
    assert load_model().version == run.challenger_version
    scores = session.scalars(select(CaseScore).where(CaseScore.is_current)).all()
    assert {s.model_version for s in scores} == {run.challenger_version}

    # Retraining on the same data can't beat the model now in use: it fails the check.
    second = training.start_training(None)
    session.expire_all()
    again = session.get(TrainingRun, second)
    assert again.status == "failed_check" and not again.passes
    assert "Fewer false alarms in only 0% of" in again.verdict  # identical models never win
    assert again.confidence["win_share"] == 0.0 and again.confidence["resamples"] >= 450
    assert again.champion_version == run.challenger_version


def test_not_enough_closed_cases_is_reported_not_crashed(session, inline_jobs):
    import_rows(session, _closed_rows(10))
    run_id = training.start_training(None)
    session.expire_all()
    run = session.get(TrainingRun, run_id)
    assert run.status == "error" and "Not enough closed cases" in run.error


def _scores(n: int = 1200, seed: int = 1):
    """Outcomes plus two sets of scores: a sharp model and a blurrier copy of it."""
    import numpy as np

    rng = np.random.default_rng(seed)
    y = (rng.random(n) < 0.5).astype(float)
    signal = y + rng.normal(0, 0.8, n)
    sharp = 1 / (1 + np.exp(-2 * signal))
    blurry = 1 / (1 + np.exp(-2 * (signal + rng.normal(0, 1.2, n))))
    return y, sharp, blurry


def test_rechecks_find_a_clearly_better_model():
    y, sharp, blurry = _scores()
    check = training.recheck(y, sharp, blurry, target=0.95, resamples=300)
    assert check["win_share"] >= 0.95 and check["diff_median"] < 0
    passes, verdict = training.decide(check, floor=0.92, min_win_share=0.80)
    assert passes and "Fewer false alarms in" in verdict and "points fewer" in verdict
    # The other way round, the blurry model is clearly worse.
    worse = training.recheck(y, blurry, sharp, target=0.95, resamples=300)
    assert worse["win_share"] <= 0.05
    assert not training.decide(worse, floor=0.92, min_win_share=0.80)[0]


def test_rechecks_are_repeatable_and_identical_models_never_pass():
    y, sharp, _blurry = _scores()
    first = training.recheck(y, sharp, sharp, target=0.95, resamples=200)
    assert first == training.recheck(y, sharp, sharp, target=0.95, resamples=200)  # fixed seed
    assert first["win_share"] == 0.0
    passes, verdict = training.decide(first, floor=0.92, min_win_share=0.80)
    assert not passes and "isn't clearly better" in verdict


def test_check_rule_recall_floor_and_first_model():
    check = {"resamples": 500, "new": {"recall": 0.90}, "win_share": 0.99, "diff_median": -3.0}
    passes, verdict = training.decide(check, floor=0.92, min_win_share=0.80)
    assert not passes and "needs 92%" in verdict  # catches too few settlements
    first = {"resamples": 500, "new": {"recall": 0.95}, "win_share": None}
    assert training.decide(first, floor=0.92, min_win_share=0.80)[0]  # no model in use yet


def test_admin_retrain_pages_flow(session, client, history, inline_jobs):
    csrf = login(client, "admin")
    assert "No retraining yet" in client.get("/admin/retrain").text
    client.post("/admin/retrain", data={"csrf_token": csrf})
    page = client.get("/admin/retrain").text
    assert "Passed the check: waiting for your approval" in page
    assert "Approve and switch models" in page and "status-card ok" in page
    run = session.scalar(select(TrainingRun).order_by(TrainingRun.id.desc()))
    client.post(f"/admin/retrain/{run.id}/approve", data={"csrf_token": csrf})
    page = client.get("/admin/retrain").text
    assert "this model is in use" in page

    client.post("/admin/retrain", data={"csrf_token": csrf})
    assert "Didn't pass the check" in client.get("/admin/retrain").text
    failed = session.scalar(select(TrainingRun).order_by(TrainingRun.id.desc()))
    resp = client.post(f"/admin/retrain/{failed.id}/approve", data={"csrf_token": csrf})
    assert resp.status_code == 409  # a model that failed the check can't be approved
    client.post(f"/admin/retrain/{failed.id}/reject", data={"csrf_token": csrf})

    log_page = client.get("/admin/training-log").text
    assert "st-approved" in log_page and "st-rejected" in log_page and "in use" in log_page

    dash = client.get("/admin/ml").text
    assert "Learned weights (layer 1)" in dash and "Landlord&#39;s track record" in dash
    assert "Recall at High" in dash and "tile " in dash and "Questionnaire points" in dash


def test_admin_has_no_call_queue_or_case_pages(session, client, history):
    login(client, "admin")
    nav = client.get("/admin/ml").text
    assert 'href="/staff/queue"' not in nav and 'href="/admin/training-log"' in nav
    resp = client.get("/staff/queue", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/admin/ml"
    case_id = session.scalar(select(Case.id))
    assert client.get(f"/staff/cases/{case_id}").status_code == 403


# --- judge ------------------------------------------------------------------------------------


def test_judge_sees_the_model_and_earlier_scores(session, client, history, inline_jobs):
    run_id = training.start_training(None)
    training.approve(run_id, None)
    session.expire_all()
    case = session.scalar(select(Case).where(Case.case_number == "97K01-2603-EV-000001"))
    tenant = next(p for p in case.parties if p.role == TENANT)
    client.post(f"/r/{tenant.token}", data=tenant_form())  # new answers: re-scored
    login(client, "judge")
    html = client.get(f"/staff/cases/{case.id}").text
    version = session.get(TrainingRun, run_id).challenger_version
    assert f"model {version}" in html
    assert "Earlier scores (1)" in html and "Now vs. then" in html


def test_judge_queue_filters_by_confidence_and_sorts(session, client, history, inline_jobs):
    run_id = training.start_training(None)
    training.approve(run_id, None)
    login(client, "judge")
    page = client.get("/staff/queue").text
    assert 'name="confidence"' in page and 'name="sort"' in page
    by_chance = client.get("/staff/queue?sort=chance").text
    assert by_chance.index("EV-000001") < by_chance.index("EV-000002")  # settler landlord first
    session.expire_all()
    level = session.scalar(
        select(CaseScore.confidence).join(Case).where(Case.case_number == "97K01-2603-EV-000001")
    )
    filtered = client.get(f"/staff/queue?confidence={level}").text
    assert "EV-000001" in filtered


# --- find your case ---------------------------------------------------------------------------


def test_find_your_case_checks_the_format_but_never_reveals_a_match(session, client):
    import_rows(session, [row(1)])
    bad = {**tenant_form(), "role": "tenant", "case_number": "12345", "last_name": "Tester1"}
    resp = client.post("/find", data=bad)
    assert resp.status_code == 422 and "copy it exactly as it appears" in resp.text
    digits = {**bad, "case_number": "97K01-2603-EV-000001", "last_name": "123"}
    assert "using letters" in client.post("/find", data=digits).text
    # Well formed but matching nothing: the same neutral thank-you as a real match.
    nomatch = {**bad, "case_number": "99K01-2601-EV-999999", "last_name": "Nobody"}
    resp = client.post("/find", data=nomatch)
    assert resp.status_code == 200 and "never says whether a case was found" in resp.text
    lower = {**bad, "case_number": " 97k01-2603-ev-000001 ", "last_name": "Tester1"}
    assert client.post("/find", data=lower).status_code == 200  # case and spaces are forgiven


# --- logs keep their real dates when the demo moves forward ---------------------------------


def test_moving_demo_dates_leaves_upload_and_training_logs_alone(session):
    from core import demo_dates

    run = import_csv(session, csv_bytes([row(1)]), filename="x.csv", kind="new")
    session.commit()
    before = run.imported_at
    demo = get_settings().demo_dir
    demo.mkdir(parents=True, exist_ok=True)
    (demo / "demo_cases.json").write_text(json.dumps({"anchor_date": "2026-03-16"}))
    assert demo_dates.roll_forward(date(2026, 3, 26)) == 10
    session.expire_all()
    assert session.get(ImportRun, run.id).imported_at == before
    assert session.scalar(select(func.count()).select_from(Case)) == 1


def test_queue_column_headers_sort_both_ways(session, client, history, inline_jobs):
    run_id = training.start_training(None)
    training.approve(run_id, None)
    login(client, "judge")
    page = client.get("/staff/queue").text
    assert 'aria-sort="ascending"' in page  # hearing date, soonest first, by default
    assert "sort=potential&amp;dir=desc" in page and "sort=confidence&amp;dir=desc" in page
    high_first = client.get("/staff/queue?sort=potential&dir=desc").text
    assert high_first.index("EV-000001") < high_first.index("EV-000002")
    assert "sort=potential&amp;dir=asc" in high_first  # clicking again reverses
    low_first = client.get("/staff/queue?sort=potential&dir=asc").text
    assert low_first.index("EV-000002") < low_first.index("EV-000001")
    assert "(reversed)" in low_first  # the Sort by menu shows the reversed order
