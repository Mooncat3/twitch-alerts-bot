# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project overview

A Telegram bot (Python + **aiogram 3.x**) that tracks Twitch and Kick streamers and sends
customizable alerts when they go live, change category, or change their stream title.
It also keeps per-broadcast history (viewers, titles, categories) and can search VOD
links on both platforms. All state lives in one SQLite database (`app/data/bot.db`);
configuration is split between a credentials `.env` file and a `config` key/value table
in that database.

## Repository layout

```
app/                    All application code (flat modules, no package/__init__.py)
  main.py               Entry point: aiogram handlers, callback routing, polling loop, alert sending
  settings.py           Bootstraps singletons: db, config, logging, shared queues (imports have side effects!)
  models.py             SQLAlchemy 2.0 models + Database class (SQLite, WAL, schema init/migration)
  platforms.py          Platform-agnostic helpers: constants, badges, URLs, parsers, StreamObject
  platform_providers.py TwitchProvider / KickProvider sharing one polling contract
  twitch_helix.py       Twitch Helix lookups, batched at the 100-item limit
  kick_api.py           Kick Public API client + OAuth client-credentials token provider
  streamer_identity.py  Learning/persisting streamer IDs and profile syncs
  streamer_view.py      Shared streamer naming/grouping logic for menus
  streamer_schema.py    Idempotent SQLite schema upgrade for stable streamer identities
  stream_tracking.py    Matching and backfilling TempStreamInfo tracking rows
  broadcast_history.py  Past-broadcast menu building without rewriting recorded names
  vod_lookup.py         VOD search for Twitch (Helix /videos) and Kick (public videos listing)
  bot_credentials.py    Credentials .env load/atomic-write + one-time migration out of SQLite
  functions.py          Grab-bag of formatting, keyboard, alert and DB helpers
  migration.py          One-off manual import from legacy JSON files (migration_data/)
  locales/*.json        One UTF-8 translation file per language (en.json is the source of truth)
  data/                 Runtime state: bot.db, .env, logs. Mostly gitignored, but see Gotchas
tests/                  Stdlib unittest suite (no pytest), one file per module
Dockerfile              python:3.12-slim; copies app/ to /app and runs `python main.py`
docker-compose.yml      Mounts ./app/data for persistence; sets TWITCH_ENV_FILE=/app/data/.env
```

## Commands

```bash
# Run tests (from repo root; 80 tests, ~2s)
python -m unittest discover -s tests

# Run a single test module
python -m unittest discover -s tests -p test_kick_api.py
# or
python -m unittest tests.test_kick_api

# Run the bot locally (needs credentials; run from inside app/)
cd app && python main.py

# Docker deployment
docker-compose up -d --build
```

Notes:
- There is no linter, formatter, or type-checker configured, and no pytest/pyproject.
  Tests are plain `unittest` (`unittest.IsolatedAsyncioTestCase` for async code).
- The Docker image uses Python 3.12; the local dev machine currently runs 3.13.3 and
  the suite must pass on it. Dependencies are pinned in `app/requirements.txt`.

## Architecture

- **Polling loop**: `main.get_streams_data` is a `while True` task that each cycle
  re-reads config, groups tracked streamers by `(platform, user_id)`, and asks each
  provider for a live snapshot via `fetch_platform_snapshot`. Diffing old vs. new
  snapshots produces changes that fan out into `send_alerts`. A profile refresh
  (rename/slug sync) runs at most every 300 s (`PROFILE_REFRESH_INTERVAL`).
- **Provider contract**: `TwitchProvider` and `KickProvider` both implement
  `fetch_live(account_ids, logins) -> (live_by_id, [(login, LiveStream)...], profiles)`
  and `fetch_profiles(account_ids)`. Platform-specific API knowledge belongs in
  `twitch_helix.py` / `kick_api.py` plus the parsers in `platforms.py`; anything
  shared belongs in `platforms.py` / `platform_providers.py`.
- **Identity model**: Streamers are identified by `(platform, user_id)`, so Twitch and
  Kick accounts never collide even with equal usernames. New subscriptions are stored
  by login/slug without an API lookup; IDs are learned later from live responses
  (Twitch) or the channel lookup (Kick). Legacy rows default to `platform='twitch'`.
- **UI routing**: All inline buttons go through `callback_data="command|arg|..."`
  handled by `process_command`'s `match` block in `main.py`. Menus are re-rendered by
  editing one pinned message per user (`edit`/`send` wrap `process_operation` with a
  retry queue); `UserEvent` rows track which menu state each user is in.
- **Credentials**: loaded from a `.env` file (`app/.env` locally; `app/data/.env` in
  Docker via `TWITCH_ENV_FILE`/`CREDENTIALS_ENV_FILE`). On startup
  `bot_credentials.migrate_credentials` moves legacy values from the SQLite `config`
  table into the file, then deletes the rows. A refreshed Twitch OAuth token is written
  back atomically (temp dir + fsync + replace) and takes precedence over env vars.
- **Settings**: everything except credentials lives in the `config` table of `bot.db`
  as `DBConfig` key/value rows; see `settings.Config.__init__` for the keys and
  defaults (`update_time`, `streamers_in_page`, `streamers_limit_by_user`, `url_*`,
  `*_user_pattern`, ...). `Config.update_config()` re-runs `__init__`, so values are
  re-read live and must not be cached across polling cycles.

## Conventions

- **Imports are flat**: modules in `app/` import each other by bare module name
  (`from models import *`, `from platforms import KICK, TWITCH`), never as a package.
  Keep new code in `app/` consistent; the Dockerfile runs from that directory.
- **Docstrings explain why**: most modules open with a one-line docstring stating
  their purpose; inline comments justify decisions (especially legacy-data
  compatibility) rather than restating the code.
- **Localization**: every user-facing string comes from a locale file via
  `user_lang["key"]` (loaded by `settings.load_languages`). `en.json` is canonical;
  every other locale must keep exactly the same `messages` keys and `{placeholder}`
  names — `tests/test_locales.py` enforces this. When adding a message, update all
  locale files.
- **HTML parse mode**: messages are parsed as HTML; interpolate any user- or
  API-supplied text through `html.escape` / `platforms._escape` and build links with
  `channel_link_html` / `platform_profile_url`.
- **Database access**: sessions come from `db.get_session()` and are used either with
  `with db.get_session() as session:` or an explicit `try/finally: session.close()`.
  Commits are explicit. The engine uses WAL; do not hold long-lived transactions.
- **Non-destructive migrations**: schema/data changes (`streamer_schema.py`,
  `migration.py`) must be idempotent and must never delete or guess-rename existing
  records; legacy rows without a platform are Twitch, rows without IDs stay
  subscribed and learn IDs opportunistically.
- **Logging**: use `%s`-style lazy formatting (`logging.warning("... %s", err)`).
  Logging is file-based (`app/data/py_log.log`, Europe/Moscow timestamps) and stderr
  is redirected to `app/data/errors.log` by `settings.py`.
- **Commits** follow the existing style: short conventional-ish messages
  (`feat: ...`, `fix: ...`, `docs: ...`, or a plain imperative sentence).

## Testing

- Follow the existing pattern in `tests/`: each file starts with
  `sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))` and then
  imports app modules flat.
- Use `unittest.IsolatedAsyncioTestCase` for async functions and
  `unittest.mock.AsyncMock` for the injected `request`/API callables; use
  `SimpleNamespace` for lightweight model stand-ins (see `test_streamer_view.py`).
- Tests that touch the database create a throwaway `Database` inside a
  `TemporaryDirectory` and dispose the engine in cleanup (see `test_bot_credentials.py`).
- **Do not import `settings.py` or `functions.py` in tests**: importing them
  instantiates `Config`, runs credential migration, opens the real `app/data/bot.db`,
  and redirects stderr — it requires a real `TELEGRAM_BOT_TOKEN`. Test the pure
  modules (`platforms`, `platform_providers`, `twitch_helix`, `kick_api`,
  `streamer_*`, `vod_lookup`, `bot_credentials`, `stream_tracking`,
  `broadcast_history`) instead, and keep new logic factored so it can be tested that
  way.
- Run the suite before finishing any change; all tests must pass.

## Gotchas

- **`app/data/bot.db` is tracked in git.** Running the bot (or anything that imports
  `settings`) modifies a version-controlled file. Do not commit incidental database
  changes; restore it (`git restore app/data/bot.db`) or leave it untouched.
  `app/data/.env` and `*.log` are gitignored — never commit credentials.
- **`settings.py` has import side effects** (DB creation, migration, logging setup,
  `streams`/queue singletons). Order matters: it must be imported before modules that
  use `db`/`config`, which is why `functions.py` does `from settings import *`.
- The bot forces IPv4 (`IPv4OnlyAiohttpSession`, `TCPConnector(family=socket.AF_INET)`);
  new HTTP clients should do the same.
- Kick quirks are intentional: thumbnails reject unknown query params (no cache-buster,
  see `preview_needs_cache_bust`), the public API has no VOD endpoint (VODs come from
  the channel videos page), and Kick IDs are learned even while offline.
- `migration.py` is a manual one-off tool reading `./migration_data/*.json`; it is not
  part of normal startup.

