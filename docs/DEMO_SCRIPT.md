# Demo script (presenter version)

About 10 minutes. Synthetic data only; say so at the start.

**Setup**

- Use two browser windows: one signed in as `admin`, one as `judge`.
- Have two CSV files ready in the court export format (see *Uploads → File format*): a few open
  cases, and some closed cases with outcomes. Include one row of the wrong kind in each, to
  show the rejection.
- On Render's free plan the site forgets uploads and retraining after 15 quiet minutes, so run
  the whole demo in one sitting.

| # | Do | Point out |
|---|---|---|
| 1 | **admin → ML dashboard** | The model in use and when it was trained. Accuracy tiles in green / amber / red against their targets. The High and Medium lines. The spread of open cases across the bands. The learned weights (green raises, red lowers) and the hand-set questionnaire points. |
| 2 | **admin → Uploads → New cases** | The upload report: new, updated, rejected. The closed row in this file is rejected with "upload it as a closed case". The new cases are scored at once. |
| 3 | **judge → Call queue** | The uploaded cases with their potential, pathway and confidence. Filter by Potential or Confidence; sort by chance. |
| 4 | **admin → Uploads → Closed cases** | More history for the model to learn from. Nothing changes in the scores until a new model is approved. |
| 5 | **admin → Retrain → Retrain now** | The page refreshes while it trains. A green "Passed the check" card (Approve / Reject) or a red "Didn't pass" card, with the side-by-side numbers and what decided it. |
| 6 | **Approve** (if it passed) | Every open case is re-scored. *Training log* shows the run, who approved it and which model is in use. |
| 7 | **judge → open a case** | The chance now names the new model and its date; *Earlier scores* shows the previous chance and how much it changed. |
| 8 | **Find your case** (no sign-in) | A badly formatted case number gets an error; a well-formed one always gets the same neutral thank-you, so the page never reveals whether a case exists. |
| 9 | **admin → Reports** | Recall held at ≥ 0.95, the learning curve, expert agreement, median intake time. |

Close with the limits: synthetic data, hand-set questionnaire points, and that scores set call
priority only, never eligibility.
