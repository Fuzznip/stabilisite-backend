# Trial board

Paired with `stabilibot` (Discord side) and `stabilisite` (`/trials` pages). The
backend owns all trial state and rules in PostgreSQL. The bot delivers messages
and reports what happens in Discord; the site is where board members and staff
work. Off unless `TRIAL_BOARD_ENABLED=true`. Once on, the board runs; nothing
needs starting or resuming, including after a bot restart.

Staff run it from the website's Trials page. That is where they record
outcomes, see a problem the bot has reported, send again or drop a message that
did not send, and, if they ever need to, pause everything (an emergency stop:
no actions and no messages until they resume).

## Settings

Staff choose the two channels, the staff and Trial Board roles, and the trial
length and reminder timings on the website (Trials, then Settings). They are
stored in one row of `trial_board_config`; the backend reads it on every
request and hands it to the bot on every poll, so both always agree and a
change applies within a poll. Saves are audited (`settings`).

Only two things stay in the environment: `TRIAL_BOARD_GUILD_ID` (which Discord
server, fixed per deployment) and `TRIAL_BOARD_API_KEY`. The other
`TRIAL_BOARD_*` variables named below are the old way to set these; if present
when the row does not exist yet they fill it in once, and are ignored after.
Until settings exist, every trial endpoint answers 409 saying so.

## How a trial runs

1. Staff invite the applicant, then accept the application on the website once
   they have joined (`PUT /applications/<id>/accept`). Accepting starts the
   trial, with a deadline `TRIAL_BOARD_TRIAL_DAYS` (14) later.
2. Trial Board members pick it up, on the site or with `/trial join`. Each
   one is announced in the trialist's private Discord channel ("X from the Trial
   Board will be helping with your trial") and can then write in that channel.
   The whole Trial Board can read every trial channel; only those who joined can write.

People see these members called "the Trial Board". In code and data they are
`volunteers`.
3. They arrange a time in the channel and play. Nothing is scheduled here.
4. Board members who took part leave a vouch: a recommendation and a note, for
   staff and the whole Trial Board to read on the website (never the trialist). Vouching without picking the trial up first is fine; it does not put them on the trial.
   The trialist is never shown that, when or by whom a vouch was given.
5. Staff read the vouches and give the verdict, which then carries itself out
   (next section).

The trialist only ever needs Discord.

## More time

Until there is a verdict, staff can `extend` a trial by 1 to 60 `days`, before or
after its end date has passed (a trial stays open until staff decide). Days are
added to the end date, or to now if that has already passed, and the new end
date cannot be more than 60 days away. The trialist is told the new date, and the
"ends soon" and "staff review needed" reminders are sent again for it. Extending
by less than the "ends soon" period does not repeat that one. To extend a trial
that has been approved, undo the approval first.

## Verdicts

`close` ends the trial at once. What follows depends on the outcome:

| Outcome | Straight away | Later |
|---|---|---|
| `declined` (needs a `reason`, 5–1000 characters, shown to the trialist) | Trialist told why in their channel. They leave the clan exactly as with `PUT /users/<id>/remove_from_clan`. Staff channel told, with a reminder to remove them in game. | 24 hours after the verdict the channel is saved as a transcript and deleted. |
| `accepted` | Trialist welcomed and told they become a Quester when the trial period ends. | At the deadline (at once if it has passed): rank `Trialist` → `Quester`, Discord roles swapped, trialist told, staff role pinged in the staff channel to set the in-game rank. 24 hours after that the channel is saved and deleted. |
| `withdrawn` | Outcome recorded, staff channel told. | Nothing. |

How it is held together:

- `trial_board_trials.membership` is the rank change still owed (`remove` or
  `promote`). `TrialBoard.settle()` carries it out and clears it; it runs after
  `close` and on every `tick`, and a failure is retried on the next one. The
  changes themselves live in `services/trial_board_members.py`, the board's
  only bridge to `users` and `applications`, and are idempotent.
- A trialist approved but no longer a `Trialist` member at the deadline (they
  left, or staff already changed their rank) is not touched; staff are told.
- `archive_at` is when the channel closes. `tick` then queues an `archive`
  job: the bot posts the transcript to its transcripts channel, deletes the
  trial channel and acknowledges with the transcript message. On that receipt
  `applications.discord_channel_id` is cleared, so applying again gets a new
  channel. A trial with no channel has nothing to archive.
- Role changes go through `helper/set_discord_role.py`, so like every other
  rank change they only reach Discord in production.
- While the board is paused nothing here advances.

## Reminders

`TrialBoard.tick()` queues these. It runs on every bot poll and whenever someone
loads the site's trials page.

| When | Message | Where |
|---|---|---|
| Trial channel silent for `TRIAL_BOARD_QUIET_DAYS` (3) | "Have you found a time?" | Trial channel, naming the trialist and volunteers in the embed (no separate ping line). Only once someone has volunteered. |
| No volunteer `TRIAL_BOARD_UNCLAIMED_DAYS` (2) after the start, or after the last volunteer stepped back | "Nobody has picked this up" | Queue channel, pinging the trial board role. |
| No vouch `TRIAL_BOARD_VOUCH_DAYS` (7) after the start | "No vouches yet" | Queue channel, pinging the volunteers. Never the trial channel. |
| `TRIAL_BOARD_CLOSING_DAYS` (5) before the deadline | "This trial ends soon" | Trial channel. |
| Deadline reached | Staff review needed | Staff channel. |

The quiet reminder fires once per silence and re-arms when someone writes again.
Quiet, unclaimed and week reminders stop once a trial has a vouch. "Silent" is measured from
the last message the bot reported (`activity`), a volunteer joining, or the start.
Deadlines never close or decide anything; they only set when an already
approved trialist is promoted.

## Who is who

- **Board members**: whoever holds the Discord role in
  `TRIAL_BOARD_VOLUNTEER_ROLE_IDS`. The bot reports each change (`role`) and the
  full list on startup (`roles`). There is no approval step.
- **Staff**: Discord role in `TRIAL_BOARD_STAFF_ROLE_IDS` when acting through the
  bot; `users.is_admin` when acting through the site.
- Role ID lists must be disjoint (one person may hold both roles).

## Database

Migrations `024` (tables), `026` (removes scheduling, adds volunteers and
activity tracking), `027` (the board runs by default; the bot's reported
problem is stored), `029` (`trial_board_config`, the settings row) and `033`
(verdict columns on trials: `reason`, `closed_at`, `membership`, `archive_at`). Tables are
`new_stability.trial_board_*`: state/worker lease, volunteers (role holders),
trials, assignments (volunteers per trial), feedback (vouches), jobs (outbox),
audit and requests (idempotency).

Applications record their Discord channel (`applications.discord_channel_id`).
Applications from before that was recorded have none; their trial has `channel = NULL` and the
trialist is messaged directly instead.

## Bot API

`POST /trial-board/actions` with `X-API-Key` and a separate server-only
`X-Trial-Board-Key` (`TRIAL_BOARD_API_KEY`). That key trusts the caller to assert
Discord identities and roles; never give it to browser code.

```json
{"guild_id": 1, "action": "join", "actor": {"id": 2, "role_ids": [3]}, "data": {"applicant": 4}}
```

Responses are `{"result": ...}`; 401 bad key, 403 wrong guild, 409 rule or
validation failure, 503 disabled/unavailable. A trial is named by `number` or by
`applicant` (their open trial).

- Board: `join`, `leave`, `vouch` (`recommendation`: `recommend`/`more_time`/
  `concern`, `notes`), `list`.
- Anyone with access (staff, board, the trialist): `get`. Vouch notes are never
  in it, and for the trialist `vouches` is always empty.
- Staff: `create` (`applicant`, `channel`, `request_id`), `extend` (`days`), `close` (`outcome`,
  and `reason` when declining),
  `pause`, `resume`, `health`, `job`, `recover` (`delivery`, `status`:
  `pending` to send again, `cancelled` to drop it, or `sent` with the `message`
  and `channel` it landed in). The bot has no commands for pause, resume, health
  or recover; staff use the website.
- Transport only (`actor: null`): `bootstrap` (`channels` to watch for conversation, and
  `board_channels` the whole board may read: open trials plus closed ones not yet archived), `channels`, `role`, `roles`,
  `activity` (`channel`), `dispatch`, `ack`, `problem` (`message`, or null to
  clear). `suspend` is still accepted from older bots and now only records a
  problem; it no longer pauses the board.

## Site API

Under the normal `X-API-Key`. The site server passes the signed-in user's Discord
ID as `user_id`; the backend works out staff/board/trialist itself and runs the
same rules as the bot. Discord IDs are returned as strings.

- `GET /trial-board/site/me?user_id=`: whether this member is staff or on the
  board, plus their own open trial. The site uses it to decide who sees the
  Trials tab and to show a trialist their trial on their own profile page.
- `GET /trial-board/site/overview?user_id=`. For staff, `staff.issues` lists
  messages that did not send (with the trialist) and `staff.bot_problem` is what
  the bot says is stopping it, or null.
- `GET /trial-board/site/trials/<id>?user_id=` (vouch notes for staff and the board, never the trialist, whose `vouches` are always empty)
- `GET /trial-board/site/settings?user_id=` (site admins only): `settings`,
  whether they are `configured`, and the server's text `channels` and `roles`
  to choose from (both null when the bot cannot be asked).
- `PUT /trial-board/site/settings` `{user_id, settings}` (site admins only):
  validates and saves; 409 with the reason if they would not work.
- `POST /trial-board/site/actions` `{user_id, action, data}` with `join`, `leave`,
  `vouch`, `extend` (`days`), `close` (`outcome`, `reason`), `pause`, `resume`, and `recover`
  (`delivery`, `status`: `pending` or `cancelled`)

Trials in these responses carry `reason`, `closed_at`, `archive_at` (when the
channel closes, null before that is known and once it is queued) and
`promotion_pending` (approved, waiting for the deadline).

## Delivery

Messages are an outbox (`trial_board_jobs`): the backend stores what to send, the
bot claims one job at a time under a lease, sends it and acknowledges with the
message ID. Each job has a fixed destination (queue, staff or trial channel) and
a receipt for the wrong one is refused. The one exception is `archive`, whose
transcript lands in a channel only the bot knows; its receipt may name any
channel except the trial channel it deletes. A lost claim becomes `uncertain` and is
never resent automatically; later messages for that trial wait until staff
settle it on the Trials page: send it again, or drop it if it did arrive or is
no longer wanted. The bot may acknowledge `cancelled` for a reminder that turned
out not to be needed.

While the queue or staff channel is misconfigured (visible to the wrong people,
bot lacks permissions, IDs disagree with the backend) the bot sends nothing and
reports why with `problem`. Staff see it on the Trials page. It clears and
sending picks up again by itself once the cause is fixed.

All writes lock the single state row, which serializes duplicate-trial, join and
idempotency checks across workers.

## Tests

Use a PostgreSQL database whose name ends in `_test`; the suite drops schemas.

```sh
python -m pip install -r requirements.txt
python -m pytest
```
