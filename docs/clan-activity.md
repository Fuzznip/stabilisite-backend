# Clan activity dashboard

Staff can open **Clan roster → Clan activity** at `/clan/activity`. The site uses the existing Discord sign-in and its Stability admin flag. The Flask endpoint independently checks for an active admin account and requires a separate credential held by the site server.

## Deploy to staging

1. Deploy the backend change first. Its existing Railway pre-deploy command applies the new PostgreSQL migration. Set `CLAN_ACTIVITY_API_KEY` to a new random secret on the backend API service and the website server in the same environment. Keep the secret in server-side configuration, alongside the normal site API key, and use a different secret for production.
2. In the same Railway environment, add a private cron service from the backend repository. Set its config file to `/railway.activity-cron.json` and use the same database credentials and `WOM_GROUP_ID` as the API service. Stability's WOM group ID is `5932`. If the project uses `WOM_API_KEY`, share it with the cron service too. The cron service needs no public domain or dashboard credentials.
3. Confirm the existing roster sync has populated `clan_accounts`. The daily job runs at 10:15 UTC. To collect the baseline before the next run, execute `python -m cron.clan_activity` once against the same environment after migrations finish.
4. Deploy the website change. Open the dashboard with a staff account and check the collection time and fresh snapshot count. Repeat with a non-admin account and verify the page denies access. Check Railway's job log after the next scheduled run.

## Reading the report

- Each window counts in-clan OSRS accounts, including alts. The report uses the roster as it stood at that refresh. The trend keeps those historical reports even if the roster changes.
- Activity means a positive change in ranked skill XP, boss or raid kill count, or hiscores activity score. The job compares adjacent snapshots whose WOM timestamps both fall inside the window. A gap between snapshots cannot be assigned to a particular play date. Unranked counters, overall XP, and the clue total are skipped. Individual clue tier gains are counted.
- A comparable account has at least one pair sharing a ranked counter. Near-both-ends coverage means the first comparable snapshot is within 36 hours of the window's start and the last is within 36 hours of the refresh. Fresh snapshot coverage counts the roster accounts whose latest usable source snapshot is at most 36 hours old.
- The first refresh establishes a baseline. Counts appear when a later refresh brings new comparable snapshots, and the 7- and 30-day windows fill over time. The collector does one bulk read and relies on Wise Old Man's existing player updates. The dashboard measures recorded progress and has no login or concurrent-player data.
- Reports and snapshots stay in PostgreSQL. The chart shows the latest 30 daily reports, with gaps for missing days and unavailable counts. A failed refresh leaves the last published report in place. The page flags reports older than 36 hours.

[Wise Old Man group endpoint](https://docs.wiseoldman.net/api/groups/group-endpoints#get-group-bulk-hiscores) · [Railway cron jobs](https://docs.railway.com/cron-jobs)
