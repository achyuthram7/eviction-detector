# Trial upload files

Four made-up CSV files for trying the admin Uploads page. Synthetic data only. Not legal advice.

The app never reads this folder. It is not part of the demo data, the tests or the build, so
nothing here changes how the prototype runs.

| File | Upload on | What it holds |
|---|---|---|
| [new_cases_1.csv](new_cases_1.csv) | New cases | 20 open cases filed in December 2026, hearings in January and February 2027 |
| [new_cases_2.csv](new_cases_2.csv) | New cases | 20 more open cases, same dates |
| [closed_cases_1.csv](closed_cases_1.csv) | Closed cases | 3,000 ended cases with outcomes, filed January 2024 to September 2026 |
| [closed_cases_2.csv](closed_cases_2.csv) | Closed cases | 3,000 more ended cases, same dates |

All four files use the same 12 made-up landlords, "Sample Landlord A LLC" to "Sample Landlord L
LLC". Landlords A to F usually settle and G to L usually don't. Each file also has one row of the
wrong kind (an open case in a closed file, an ended case in a new file), so the upload report
shows one rejected row with the reason.

## How to try them

1. Download the files. On GitHub, open a file and use the download button ("Download raw file").
2. Sign in to the site as the admin and open **Uploads**.
3. Upload `new_cases_1.csv` on the **New cases** card. The report shows 20 cases added and 1
   rejected. The new cases are scored straight away and appear in the judge's call queue as
   "No response — needs outreach", with letters ready on **Links & letters**.
4. Upload `closed_cases_1.csv` on the **Closed cases** card. Scores don't change yet.
5. Open **Retrain** and press **Retrain now**. The new model should pass the check, because it
   learns these landlords' history. Approve it and every open case is scored again. The trial
   cases now show reasons like "this landlord resolved 188 of 249 past cases without a judgment".
6. Upload `closed_cases_2.csv` and retrain again. This time the check should say the new model
   isn't clearly better, since the model in use already learned the same pattern. That is the
   check doing its job: the model in use stays.
7. Upload `new_cases_2.csv` to add 20 more cases to the queue.

Each closed file also works on its own: either one, uploaded first, gives a retrain that passes.

What we saw on a fresh copy of the demo (17 December 2026): the retrain on closed file 1 had fewer
false alarms in 99% of 500 re-checks (about 9 points fewer) while still catching 95% of
settlements. The retrain on closed file 2 after that had fewer false alarms in only 68% of
re-checks and did not pass (it needs 80%).

The live demo resets to its starting data after about 15 minutes without visitors, so do the
steps in one sitting.

## Making fresh copies

The new-case hearings are 4 to 8 weeks after filing. Once those dates have passed, make new files
dated from today:

```
python trial_uploads/make_trial_files.py
```

Or give a date: `python trial_uploads/make_trial_files.py 2027-03-01`. The script uses only the
Python standard library and writes the four files into this folder.
