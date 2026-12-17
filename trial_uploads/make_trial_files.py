"""Make the four trial upload files in this folder (synthetic data only).

These files are for trying the admin Uploads page by hand. The app never reads this folder:
it is not part of the demo data, the tests or the build.

new_cases_1.csv, new_cases_2.csv
    20 open cases each, filed in the 12 days before the chosen date, with first hearings
    4 to 8 weeks after filing. Upload on the "New cases" card: they are scored and join the
    judge's call queue.
closed_cases_1.csv, closed_cases_2.csv
    3,000 ended cases each (filed Jan 2024 to about three months before the chosen date).
    Upload on the "Closed cases" card, then press "Retrain now". Whether a case settled depends
    on the landlord and on how much time there was before the first hearing, a pattern the demo
    model barely uses, so a retrained model has something real to learn.

All four files use the same 12 made-up landlords ("Sample Landlord A LLC" to "L"), so the new
cases get landlord history once the closed cases are uploaded. Each file also has ONE row of the
wrong kind (an open case in a closed file, an ended case in a new file) to show the upload
rejecting it with a reason.

Usage: python trial_uploads/make_trial_files.py [today YYYY-MM-DD]
Run it again with a later date if the hearings in the new-case files have passed.
"""

from __future__ import annotations

import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent
COLUMNS = (
    "case_number,court_id,filing_date,case_type,amount_claimed,hearing_datetime,"
    "first_hearing_datetime,plaintiff_id,plaintiff_attorney,defendant_count,defendant_names,"
    "phone,mailing_address,latest_event,latest_event_date,disposition_type,disposition_date,"
    "confidential_flag,sealed_flag,plaintiff_name,export_date"
).split(",")
COURTS = ("97K01", "97K02", "98K01", "99K01")
LETTERS = "ABCDEFGHIJKL"
SETTLES = {i: i < 6 for i in range(12)}  # landlords A-F usually settle, G-L usually don't
SETTLE_HI, SETTLE_SLOPE = 0.85, 0.6
# Varied, made-up tenant names. The app matches names ignoring digits, so "Sample Tenant1" and
# "Sample Tenant2" would look like one person with many past evictions.
FIRST = (
    "Avery Blake Casey Dana Elliot Frankie Gale Harper Indy Jordan Kendall Logan Morgan Noel "
    "Oakley Parker Quinn Reese Sage Taylor Uri Val Wren Yael Zion Ari Bo Cam Dev Emery Finn "
    "Gray Hollis Ira Jules Kai Lane Marlo Nico Ollie Peyton Remy Shay Tatum Umber Vesper "
    "Winter Xen Yuri Zuri"
).split()
LAST = (
    "Abbott Barlow Carver Dalton Ellery Fairbanks Garrison Hadley Ingram Jarvis Kessler "
    "Lockhart Mercer Norwood Oakes Pembroke Quimby Radcliffe Sutter Thatcher Upton Vance "
    "Whitlock Yardley Zeller Ashby Brandt Corwin Draper Easton Fenwick Gentry Holloway Iverson "
    "Jessup Kimball Langford Merritt Nolan Osgood Prescott Quill Rowley Sheldon Tolliver "
    "Underhill Varney Winslow Yates Zimmer Alcott Bramwell Crane Dorsey Everly Fowler Granger "
    "Hartley Irwin Jennings"
).split()
PEOPLE = [(f, la) for la in LAST for f in FIRST]
random.Random(7).shuffle(PEOPLE)
# First names used only in the new-case files, so a new tenant never shares a name with someone
# in the closed files (that would show up as "prior eviction filings").
NEW_FIRST = (
    "Adrian Bailey Carmen Dorian Esme Felix Gemma Hugo Iris Jasper Kira Leon Mila Nora Otis "
    "Pia Rafael Selma Theo Vera Wade"
).split()


def name_for(seq: int) -> str:
    first, last = PEOPLE[(seq - 900001) % len(PEOPLE)]
    return f"{first} {last}"


def new_name(j: int) -> str:
    return f"{NEW_FIRST[j % len(NEW_FIRST)]} {LAST[(7 * j) % len(LAST)]}"


def landlord(i: int) -> tuple[str, str]:
    return f"5a{i + 1:014x}", f"Sample Landlord {LETTERS[i]} LLC"


def open_row(
    rng: random.Random, seq: int, filed: date, today: date, i: int, name: str | None = None
) -> dict:
    court = rng.choice(COURTS)
    pid, pname = landlord(i)
    hearing = filed + timedelta(days=rng.randint(28, 56))
    return {
        "case_number": f"{court}-{filed:%y%m}-EV-{seq:06d}",
        "court_id": court,
        "filing_date": filed.isoformat(),
        "case_type": "EV",
        "amount_claimed": f"{rng.uniform(700, 5500):.2f}",
        "hearing_datetime": f"{hearing.isoformat()}T09:00",
        "first_hearing_datetime": f"{hearing.isoformat()}T09:00",
        "plaintiff_id": pid,
        "plaintiff_attorney": "true" if rng.random() < 0.7 else "false",
        "defendant_count": "1",
        "defendant_names": name or name_for(seq),
        "phone": "317-555-0100",
        "mailing_address": f"{seq} Sample Way Apt {seq % 40 + 1}, Testville, IN 46{seq % 1000:03d}",
        "latest_event": "served",
        "latest_event_date": filed.isoformat(),
        "disposition_type": "",
        "disposition_date": "",
        "confidential_flag": "false",
        "sealed_flag": "false",
        "plaintiff_name": pname,
        "export_date": today.isoformat(),
    }


def close(rng: random.Random, row: dict, filed: date, settled: bool) -> dict:
    ended = filed + timedelta(days=rng.randint(30, 80))
    if settled:
        event = rng.choice(("dismissed", "agreed_judgment"))
        kind = "dismissed_on_payment" if event == "dismissed" else "agreed_pay_and_stay"
    else:
        event = kind = rng.choice(("default_judgment", "judgment_after_trial"))
    row.update(
        latest_event=event,
        latest_event_date=ended.isoformat(),
        disposition_type=kind,
        disposition_date=ended.isoformat(),
    )
    return row


def settle_chance(row: dict, filed: date, i: int) -> float:
    """The landlord sets the base chance; more time before the first hearing adds a lot."""
    gap = (date.fromisoformat(row["hearing_datetime"][:10]) - filed).days  # 28-56 days
    base = SETTLE_HI if SETTLES[i] else 1 - SETTLE_HI
    return min(0.97, max(0.03, base + SETTLE_SLOPE * (gap - 42) / 14))


def write(name: str, rows: list[dict]) -> None:
    with open(OUT / name, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def closed_file(rng: random.Random, seq: int, today: date, n: int) -> tuple[list[dict], int]:
    start, last = date(2024, 1, 1), today - timedelta(days=90)
    rows = []
    for _ in range(n):
        filed = start + timedelta(days=rng.randrange((last - start).days))
        i = rng.randrange(12)
        row = open_row(rng, seq, filed, today, i)
        rows.append(close(rng, row, filed, rng.random() < settle_chance(row, filed, i)))
        seq += 1
    rows.sort(key=lambda r: r["filing_date"])
    rows.append(open_row(rng, seq, today - timedelta(days=10), today, 0))  # wrong kind: open
    return rows, seq + 1


def new_file(
    rng: random.Random, seq: int, today: date, n: int, j: int
) -> tuple[list[dict], int, int]:
    rows = []
    for k in range(n):
        filed = today - timedelta(days=rng.randint(1, 12))
        rows.append(open_row(rng, seq, filed, today, k % 12, new_name(j)))
        seq, j = seq + 1, j + 1
    rows.sort(key=lambda r: r["filing_date"])
    old = today - timedelta(days=120)
    wrong = close(rng, open_row(rng, seq, old, today, 6, new_name(j)), old, False)
    rows.append(wrong)  # wrong kind: this case has already ended
    return rows, seq + 1, j + 1


def main(today: date) -> None:
    rng = random.Random(14)
    seq = 900001
    for k in (1, 2):
        rows, seq = closed_file(rng, seq, today, 3000)
        write(f"closed_cases_{k}.csv", rows)
    j = 0
    for k in (1, 2):
        rows, seq, j = new_file(rng, seq, today, 20, j)
        write(f"new_cases_{k}.csv", rows)
    print(f"Wrote 2 closed-case and 2 new-case files to {OUT} (today = {today})")


if __name__ == "__main__":
    main(date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today())
