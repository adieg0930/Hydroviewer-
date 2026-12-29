# HydroViewer with shared gauge data

GitHub downloads the airport and DCP data every 10 minutes and publishes it next to the program.

## Set up
1. Create a new **public** repository.
2. Add `index.html`, `collect.py` and `README.md` (Add file > Upload files).
3. Add file > Create new file, name it `.github/workflows/collect.yml`, paste in the contents of `collect.yml`.
4. Settings > Pages > Source: **GitHub Actions**.
5. Actions > Collect rain data > Run workflow. Open the run and read the "Download gauge data" log.
6. Open `https://YOURNAME.github.io/YOURREPO/`.

## Notes
- Offices collected are set by `CWAS` in `collect.yml`. Other offices still ask IEM directly.
- The obs line shows the age of the shared data. Data over 45 minutes old is ignored and IEM is used.
- GitHub can run scheduled jobs late or skip them, and turns schedules off in a public repository
  after 60 days with no activity (re-enable it on the Actions tab).
