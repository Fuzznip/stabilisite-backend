# stabilisite-backend: agent instructions

Flask + SQLAlchemy + Alembic API on Postgres for the Stability OSRS clan, deployed on Railway. It is one of four repos that run as one system: `stabilibot`, `stabiliserver`, `stabilisite-backend`, `stabilisite` (all under `github.com/Fuzznip`).

## Branch and PR flow

- `staging` is the default branch. `main` is the release branch.
- Flow: task branch → pull request into `staging` → release pull request `staging` → `main`.
- Cut task branches from `origin/staging`, and open every pull request against `staging`. Use `origin/main` as the base only for a production hotfix.
- Open a `staging` → `main` release pull request only when asked for a release.
- Never commit to or push `staging` or `main` directly.
- Merging to `staging` deploys the Railway `staging` environment (staging database, staging bot in the Discord test server). Merging to `main` deploys production.
- The `dev` branch is unused. Do not base work on it or open pull requests against it.

## What this repo owns

- The database and all domain logic: users, ranks, splits, applications, calendar, and events (bingo, BOTW, conquest, raids, clog). It is the only repo that touches Postgres or runs migrations.
- Scoring, event progression, permissions and validation live here (`services/`, `event_handlers/`), not in the site, the bot or stabiliserver.
- Discord: this repo never calls `discord.com` and never uses the Discord SDK. To do something in Discord, add an endpoint to the bot's `api/v1.py` and a thin wrapper in `helper/discord_helper.py`, then call the wrapper. Some older code calls the bot directly (for example `endpoints/discord_management.py`); do not copy that pattern.
- Bot calls run only in the Railway environments that have a bot, `production` and `staging` (`discord_sync_enabled()` in `helper/discord_helper.py`). Everywhere else, including pull request environments and local runs, they are no-ops.
- Roles, categories and channels are referred to by name, so the same code works in the production server and the test server. Do not hardcode Discord IDs.

## Cross-repo changes

- When a change alters a contract (endpoint path, payload shape, auth, env var), find every consumer in the other repos and change them in the same task: one branch and one pull request per repo, same task name, each description linking the others and stating the merge order.
- The provider merges and deploys before the consumer. Prefer additive changes (new field or endpoint, old one kept) so each pull request is safe to deploy alone.
- Schema changes need an Alembic migration in `migrations/` in the same pull request.
- New env vars go in `.example.env` and are called out in the pull request, because they are set in Railway by hand, once for staging and once for production.
- `USAGE.md` documents which endpoints the conquest UI uses. Update it when those change.

## Verification

- Run `pytest` before calling work done. It needs Postgres; `.github/workflows/pytest.yml` shows the env vars CI uses.
- Never commit `.env` files or secrets.
