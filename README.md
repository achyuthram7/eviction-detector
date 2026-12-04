# Eviction Settlement Opportunity Detector — prototype (Team 14)

> **Prototype — synthetic data only. Not legal advice.** Every name, address, phone number, case
> number and outcome in this repository is generated. Court IDs use county numbers that do not
> exist in Indiana, and phone numbers use the 555-01xx range reserved for fiction.

A court-facing tool for Indiana small-claims eviction (EV) cases. It reads the court's daily case
export (simulated here), invites tenants and landlords to answer a short questionnaire through a
private link or QR code, and ranks open cases so court staff can reach the ones most likely to
settle **before the first hearing**, when diversion (mediation, payment plans, agreed move-outs,
rental assistance) is easiest to arrange.

The tool is **advisory only**. Scores set call priority, never eligibility: it never blocks,
delays or decides anything, every case still gets the standard diversion offer, and it never
writes to Odyssey; staff record official events there themselves. Each score comes with 2–4
plain-language reasons. A party's answers are never shown to the other party; the judge and court
staff can see both.

---

## Quick start

**Docker** (any OS):

```bash
docker compose up
```

Open http://localhost:8000. The first start builds the synthetic data, runs the tests and writes
the reports, which takes 2–3 minutes. Later starts reuse the data volume. To reset, run
`docker compose down -v`.

**Local Python 3.11+:**

```bash
make setup && make seed && make run
```

Without `make` (e.g. on Windows), use the same commands through `manage.py`:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python manage.py demo
.venv/Scripts/python manage.py run
```

`make demo` (= `python manage.py demo`) does a fresh seed plus tests and every report, which is
everything the demo below needs. `make seed` alone takes about 25 seconds.

<details>
<summary>Windows troubleshooting</summary>

- **"The filename or extension is too long"** when importing compiled packages: the project
  folder path is too long for Windows' 260-character limit. Move the project to a short path
  such as `C:\dev\eviction-detector`, or create the virtual environment at a short path.
- **"An Application Control policy has blocked this file"**: Windows Smart App Control can block
  freshly downloaded compiled wheels (e.g. pandas). Either use Docker, or build the venv on an
  Anaconda Python whose scientific packages are already trusted:
  `python -m venv --system-site-packages .venv`, then
  `pip install fastapi uvicorn python-multipart faker "qrcode[pil]" ruff`.
</details>

## Demo logins (synthetic)

| Role | Username | Password | Can |
|---|---|---|---|
| Judge | `judge` | `judge-demo` | read-only call queue (filter by potential and confidence, sort) and case pages: both parties' answers, reasons, the model behind each chance and earlier scores |
| Admin | `admin` | `admin-demo` | ML dashboard, closed-case and new-case uploads, retrain with champion-vs-challenger check and approval, training log, **Links & letters** (each party's private link, QR code and printable letter, restricted cases badged), audit log, reports. No call queue or case pages. |

Passwords are stored as scrypt hashes. Change `SECRET_KEY` before sharing a demo.

**Demo guide** (`demo_guide: true` in `config/app.yaml`): the home page shows short *Try the
prototype* steps, the sign-in page lists these sign-ins for the roles that are switched on, and
*Find your case* lists a few trial case numbers with their tenant's last name and landlord. Turn
all three off with `demo_guide: false` or `DEMO_GUIDE=false`; do that for anything but the
synthetic demo, because it shows case numbers and names. Every page also has a short *How to use
this page* box at the top (in English and Spanish on the tenant and landlord pages).

The clerk and facilitator roles were removed in December 2026, along with the facilitator's
casework (call log entry, status changes, diversion checklist, review queue); old accounts are
switched off. The admin now prints the party letters. To pause a remaining role, leave it out of
`active_staff_roles` in `config/app.yaml` (or `ACTIVE_STAFF_ROLES`): paused accounts get a message
at sign-in and any open session is signed out.

**Data on the free Render plan is temporary.** After about 15 minutes without visitors, and on
every deploy, the site starts again from the demo data built into the image: uploads, retrained
models, the training log, score history and submitted answers are all lost. Keep a run going
in one sitting, run it locally, or use a paid plan with a disk (see `render.yaml`).

## 5-minute demo script

A presenter version with talking points is in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

1. **Admin → ML dashboard.** The model in use, its accuracy as green / amber / red tiles
   (recall, false alarms, precision, AUC), the High and Medium lines, how the open cases spread
   across the bands, the learned weights and the hand-set questionnaire points.
2. **Admin → Uploads → New cases.** Upload a CSV of open cases (court export format; see
   *File format* on the page). The report shows new, updated and rejected rows with reasons; a
   row that already has an outcome is rejected with "upload it as a closed case". The new cases
   are scored straight away.
3. **Admin → Uploads → Closed cases.** Upload a CSV of cases that have ended, with their
   outcomes. Nothing changes in the scores yet.
4. **Admin → Retrain → Retrain now.** A challenger is trained and compared with the model in use
   on the newest held-back cases: a green "Passed the check" card with **Approve** / **Reject**,
   or a red "Didn't pass the check" card, with the side-by-side numbers. Approving switches models
   and re-scores every open case. Every run is listed in *Training log*.
5. **Judge → Call queue.** Filter by Potential and Confidence, sort by hearing date, potential,
   confidence or chance. Open a case: the chance shows the model that produced it and its date,
   and *Earlier scores* lists every previous score with how the chance has changed since.
6. **Tenant → Find your case.** Use a trial case from the box at the top. A case number in the
   wrong format, or a last name without letters, gets an error; a well-formed one always gets the
   same neutral thank-you, so the page never says whether what was typed matched a case.
7. **Admin → Links & letters.** Cases marked "Needs outreach" with each tenant's and landlord's
   private link: open one to answer as that person, or tick several and print their letters (one
   per page, QR code, tenant mailing address for a window envelope). Printing is logged.
8. **Admin → Reports** (`reports/summary.md`): recall held at ≥ 0.95, the false positive learning
   curve, expert agreement and median intake time.

The `data/demo/*.csv` files in the repository are example exports from when the demo was
generated. Make your own upload files for the live site: its demo data is rebuilt on every deploy.

## Tests and evaluation commands

| Command | What it does | Output |
|---|---|---|
| `make test` | pytest: the 16 section-G scenarios plus unit, web and guard tests | `reports/test_results.xml` |
| `make lint` | `ruff check` + `ruff format --check` | — |
| `make eval-model` | time split; threshold for recall ≥ 0.95 on validation; AUC, calibration, staircase; recall/FPR/precision with bootstrap CIs | `reports/model_eval.md` + PNGs |
| `make eval-learning` | 12-week feed with weekly retraining, fixed holdout, champion–challenger log, FPR vs. training size, exploration sample | `reports/learning.md`, `champion_log.csv` |
| `make expert-pack` | 50 blind scenarios stratified by tier and pathway | `reports/expert_pack/packet.html`, `ratings.csv` |
| `make expert-compare RATINGS=ratings.csv` | Spearman, top-tier overlap, 10 largest disagreements | `reports/expert_compare.md` |
| `make usability` | median intake time from recorded timestamps (real and seeded reported separately) | `reports/usability.md` |
| `make summary` | one-page summary of everything above | `reports/summary.md` |
| `make eval-all` | all evaluations, then the summary | — |
| `make purge [DAYS=90]` | delete intake details N days after closure, keep aggregate counts | console + audit log |
| `make import FILE=path.csv` | import an export from the command line | console |

Without real expert ratings, `expert-compare` uses `ratings_simulated.csv`, which is labelled
SIMULATED everywhere it appears. During the testing window, have experts fill in
`reports/expert_pack/ratings.csv` and run `make expert-compare RATINGS=reports/expert_pack/ratings.csv`.

## Configuration

| File | Holds |
|---|---|
| `config/app.yaml` | case-number pattern, claim cap, restriction rule, diversion day counts, retention days, disposition-code map |
| `config/scoring.yaml` | model settings, recall targets, Layer 2 weights, confidence points, reason wording, evaluation settings |
| `config/synthetic.yaml` | generator volumes, **PLACEHOLDER** outcome mix and effect sizes |
| `app/locales/*.yaml` | English and Spanish intake text (Spanish is a draft for translator review) |

## Deployment notes

The image runs on any container host (`docker build .`). One process serves everything on
`$PORT` (default 8000), and SQLite lives in `/app/data` (mount a volume or disk there). The
container starts as root only to make that folder writable, then runs as `appuser` (uid 1000).

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SECRET_KEY` | **yes** outside a laptop demo | dev value | signs staff session cookies |
| `PUBLIC_BASE_URL` | yes, for QR codes | `RENDER_EXTERNAL_URL` on Render, else `http://localhost:8000` | the address QR codes and party links point to |
| `DATABASE_URL` | no | `sqlite:///data/app.db` | SQLAlchemy URL |
| `SQLITE_BUSY_TIMEOUT` | no | `30` | seconds a write waits for SQLite's lock before the import page asks the user to retry |
| `APP_TODAY` | no | real date | freeze "today" (YYYY-MM-DD) for a reproducible demo |
| `DEMO_KEEP_DATES_CURRENT` | no | `demo_keep_dates_current` in `config/app.yaml` (`true`) | move the synthetic demo's dates forward to today; turn off for any non-demo data |
| `ACTIVE_STAFF_ROLES` | no | `active_staff_roles` in `config/app.yaml` | comma-separated staff roles that can sign in; the rest are paused |
| `SEED_ON_START` | no | `true` | Docker: build demo data on first start |
| `DATA_DIR`, `REPORTS_DIR` | no | `data/`, `reports/` | where generated files go |

There are no runtime network calls: HTMX is vendored, there are no CDNs or web fonts, and a
Content-Security-Policy restricts pages to their own origin. Put the app behind HTTPS, since
party links carry a bearer token.

### Render

`render.yaml` is a Render Blueprint: in the Render dashboard choose **New → Blueprint**, pick this
repository and apply. It creates one Docker web service on the **free** plan and generates
`SECRET_KEY`.

- The free plan has no persistent disk, so the image is built with `SEED_AT_BUILD=true`: the demo
  data, tests and reports are generated during the build (a few minutes). The app uses the real
  date and moves every demo date forward to match it (`demo_keep_dates_current` in
  `config/app.yaml`), so hearings stay upcoming however long ago the image was built.
- The service sleeps after 15 minutes without visits; the next visit takes about a minute to
  wake it. Every wake-up or restart returns to the clean demo, so **anything entered on the site
  (intakes, statuses, imports) is lost**. Run usability sessions on a local copy, or switch to a
  paid plan with a disk (see the comment in `render.yaml`).
- Each push to `main` rebuilds and redeploys, which regenerates the demo data: case numbers and
  party links change, so make scenario cards after the last deploy.

The demo passwords above are public, so anyone with the URL can sign in. Share the address only
with the team.

## Repository layout

```
app/      FastAPI routes, Jinja2 templates, static files, locales
core/     models, import/sync, status, reconciliation, intake, features, model, scoring, audit, retention
synth/    synthetic data generator and seed pipeline
eval/     evaluation and expert-review scripts
config/   YAML settings (see above)
data/     generated data (git-ignored) and demo import files (committed)
tests/    pytest suite (tests/test_scenarios.py = section G)
docs/     ARCHITECTURE.md, MODEL_CARD.md, DEMO_SCRIPT.md
```

## Limitations and next steps

- **Synthetic data only.** Reported metrics show the system works as designed and that the
  learning mechanism behaves as intended. They say nothing about real-world accuracy. The outcome
  mix and effect sizes are placeholders; replace them with Indiana's published *Methods of
  Disposition* shares for EV cases.
- **Court procedure placeholders** (PLAN.md §14B): Odyssey checklist and order text,
  dismissal-to-status mapping, calendar vs. court days, retention period, restriction trigger,
  and use of sealed cases in aggregate training. All of these need court confirmation.
- **Recall ≥ 0.95 makes the High tier broad** (most cases). The false positive rate is the cost;
  the learning report shows how it moves with more data.
- **Layer 2 weights are hand-set.** Once pilot intake data exists, fit them from outcomes.
- **Prototype security:** tokens are stored in plain text so letters can be reprinted. Production
  should hash tokens, add rate limiting to `/find`, use real identity management, and move to a
  managed database.
- **Next steps:** (1) obtain a real historical Odyssey export and re-run `eval-model`; (2) run a
  **silent pilot**: score live cases without acting on them, then compare with recorded outcomes;
  (3) usability sessions with tenants and landlords (median time is in `usability.md`); (4) expert
  ratings with the packet; (5) translator review of the Spanish text.
