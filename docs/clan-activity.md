# Clan activity dashboard

Staff can open **Clan roster → Clan activity** at `/clan/activity`. The site uses the existing Discord sign-in and its Stability admin flag. The Flask endpoint independently checks for an active admin account and requires a separate credential held by the site server.

## Deploy to staging

1. Deploy the backend change first. Its existing Railway pre-deploy command applies the new PostgreSQL migration. Set `CLAN_ACTIVITY_API_KEY` to a new random secret on the backend API service and the website server in the same environment. Keep the secret in server-side configuration, alongside the normal site API key, and use a different secret for production.
2. In the same Railway environment, add a private cron service from the backend repository. Set its config file to `/railway.activity-cron.json` and use the same database credentials and `WOM_GROUP_ID` as the API service. Stability's WOM group ID is `5932`. If the project uses `WOM_API_KEY`, share it with the cron service too. The cron service needs no public domain or dashboard credentials.
3. Confirm the existing roster sync has populated `clan_accounts`. The daily job runs at 10:15 UTC. To collect the baseline before the next run, execute `python -m cron.clan_activity` once against the same environment after migrations finish.
4. Deploy the website change. Open the dashboard with a staff account and check the collection time and fresh snapshot count. Repeat with a non-admin account and verify the page denies access. Check Railway's job log after the next scheduled run.

## Reading the report

- Each rolling window counts linked Stability members on the roster at the refresh. The trend keeps those historical reports even if the roster changes.
- Activity means a positive change in ranked skill XP, boss or raid kill count, or hiscores activity score. The job compares adjacent snapshots whose WOM timestamps both fall inside the window. A gap between snapshots cannot be assigned to a particular play date. Unranked counters, overall XP, and the clue total are skipped. Individual clue tier gains are counted.
- A comparable account has at least one pair sharing a ranked counter. Near-both-ends coverage means the first comparable snapshot is within 36 hours of the window's start and the last is within 36 hours of the refresh. Fresh snapshot coverage counts the roster accounts whose latest usable source snapshot is at most 36 hours old.
- The first refresh establishes a baseline. Counts appear when a later refresh brings new comparable snapshots, and the 7- and 30-day windows fill over time. The rolling collector reads bulk hiscores once and relies on Wise Old Man's existing player updates. The dashboard measures recorded progress and has no login or concurrent-player data.
- Reports and snapshots stay in PostgreSQL. The daily view shows the latest 30 reports, with gaps for missing days and unavailable counts. A failed refresh leaves the last published report in place. The page flags reports older than 36 hours.

[Wise Old Man group endpoint](https://docs.wiseoldman.net/api/groups/group-endpoints#get-group-bulk-hiscores) · [Railway cron jobs](https://docs.railway.com/cron-jobs)

## Member and calendar reports

- The daily refresh records the current roster and known links to Stability site users. It attributes comparable Wise Old Man snapshots to the recorded account owner. Linked mains and alts count once per person, including in each activity category. Accounts without a link stay in the account coverage count and are excluded from member totals.
- Month and quarter views use completed UTC calendar periods. Year over year defaults to the same completed quarter in the prior year. It also offers completed calendar years and YTD through the last completed UTC day. Changes appear once each side has comparable snapshots and recorded roster coverage near the period endpoints.
- Participation is active linked members divided by linked members with comparable snapshots. Retention looks at the immediately preceding matching period. Eligible prior active members are still on the recorded roster at the latest capture near the current period end and have usable observations near both ends of their current membership window.
- The member view uses the source date of the latest gain snapshot and counts weeks in which WOM recorded gains. Quarter consistency counts months with a positive pair of observations wholly inside that month. First-30-day activation uses recorded site join dates and counts only new members with comparable evidence inside their first 30 days.
- Membership mappings are forward-looking. After this migration, the first refresh starts member history, even if the earlier account-only collector has already run. Previously captured account-only reports remain in the database. The staff page skips them when displaying member trends. Rolling member windows populate first, and calendar comparisons become available as both periods accumulate evidence.

## Monthly gains

The same job publishes the daily report first, then reads group membership and [WOM bulk gains](https://docs.wiseoldman.net/api/groups/group-endpoints#get-group-bulk-gains). It fills missing months back to the group's creation, newest first. Allow a few minutes on the first run. Each month commits separately, so a restart resumes unfinished history. Normal runs refresh month-to-date through the previous UTC day and finalize the previous month at rollover. There is no separate scheduler, file upload or new key for this chart.

- Deploy the backend first. The migration joins the event and activity revisions and adds `clan_activity_months`. Verify `flask db current` reports `5ac38e2f6d41` or a successor. Check the staff-only `GET /clan/activity` response for `monthly` after the job runs. The web page uses the same credentials and private cache policy as the existing dashboard.
- EHP and EHB use positive WOM gains from ranked counters. Both snapshots must fall inside the month and within the account's latest membership. The bar includes comparable unlinked accounts. Its label counts distinct linked owners with positive progress on a non-efficiency metric. The dashed line averages combined gains over three consecutive full months. Missing measurements stay blank. Neither measure gives login time.
- The backfill uses the current WOM roster and the Stability links at collection. Departed players are absent from reconstructed months. Completed months stay fixed as membership changes. The calendar comparison below the chart uses recorded membership over time, so headcounts can differ. Backfilled totals do not create historical daily observations or retention data.

## Member rankings

Migration 041 adds a nullable `rankings` column on the existing daily report. No extra service or secret is required. After the roster sync, run `python -m cron.clan_activity` and check that the admin page shows three ranking periods. Test a member account for denial before releasing the website.

- The job requests 12 paced WOM bulk gain windows per refresh. Each 30-, 60- and 90-day window ends at UTC midnight, with comparisons ending 30, 60 and 90 days earlier. The first run can show movement immediately. All comparisons use the same roster and current account links, excluding former members and gains before an account’s most recent join.
- A ranked member needs progress beyond efficiency changes, with comparable EHP and EHB counters. Gains are summed across linked accounts before rounding. Each metric uses competition ranking (1, 1, 3). The share is for the first ten displayed rows before search. Unranked comparisons have no movement.
- The daily report publishes first. Rankings publish together after all reads succeed. A failure leaves the previous complete leaderboard visible with its date and still allows monthly collection. Rerun the same command to retry. The staff page reads PostgreSQL only through the existing private API.
