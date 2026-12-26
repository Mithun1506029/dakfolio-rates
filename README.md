# dakfolio-rates

Public file `rates.json` with the latest official small-savings interest rates.
The Dakfolio app downloads it when it opens (with internet) and uses it only if
it passes the app's checks.

- `update_rates.py` reads the official National Savings Institute table
  (https://www.nsiindia.gov.in/InternalPage.aspx?Id_Pk=132).
- `.github/workflows/update-rates.yml` runs it every Monday and Thursday.
  `rates.json` changes only when the table has new data and every check passes.
- If a rate moves by more than 1 point, or the page layout changes, the run
  FAILS (GitHub sends an e-mail) and the old file stays. Then check the official
  notification and edit `rates.json` by hand (raise `version` by 1).
