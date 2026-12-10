# Twitch Alerts Bot

A Telegram bot built with Python (`aiogram`) that tracks Twitch streams and sends customizable notifications. 

## Features
- **Twitch Integration**: Automatically monitors streamers and sends alerts when they go live, change categories, or update their stream title.
- **Configurable**: Configured via a SQLite/database backend.
- **Dockerized**: Easy deployment using Docker and Docker Compose.
- **Multi-language Support**: Designed to support multiple languages for user interactions.

## Prerequisites
Before you begin, ensure you have the following:
- Docker and Docker Compose installed on your machine.
- A Telegram Bot Token (obtained from [@BotFather](https://t.me/botfather)).
- Twitch API credentials (Client ID and Client Secret) from the [Twitch Developer Console](https://dev.twitch.tv/console).

## Installation and Setup

1. **Clone the repository:**
   ```bash
   git clone <your-repository-url>
   cd twitch-alerts-bot
   ```

2. **Configure the bot:**
   For a new Docker deployment, copy `app/.env.example` to `app/data/.env` and set `TELEGRAM_BOT_TOKEN`, `TWITCH_CLIENT_ID`, and `TWITCH_CLIENT_SECRET`. `TWITCH_OAUTH` can be left blank; the bot fetches an app token when needed and saves it in the same file. Other settings stay in the `config` table in `app/data/bot.db`. If you are upgrading, see below.

3. **Deploy with Docker Compose:**
   Run the following command to build the image and start the container in the background:
   ```bash
   docker-compose up -d --build
   ```

4. **Data persistence:**
   Compose mounts `app/data` for the SQLite database, logs, and credentials `.env` file. The bot needs write access to that directory so it can replace `.env` when refreshing the Twitch token. The default `.env` files and the data directory are excluded from Docker builds.

## Upgrading an existing deployment

Stop the old bot and make a private backup of the SQLite database before upgrading. On startup, the upgraded bot migrates `bot_token` to `TELEGRAM_BOT_TOKEN` along with the three legacy Twitch credentials. It fills only missing or empty `.env` entries, then removes the legacy credential rows from SQLite. If the write fails, startup stops and leaves the rows in place so you can fix the file permissions and retry. The Telegram token is migrated even if the Twitch credentials have already been moved.

- **Docker Compose:** The writable file is `app/data/.env`. If you already configured credentials in the old `app/.env`, move those entries to `app/data/.env` before starting the upgraded container. If all credentials are still in SQLite, no manual copy or empty `.env` is required.
- **Running Python directly:** The default file is `app/.env`. Set `CREDENTIALS_ENV_FILE` to use a different path (relative paths are resolved from `app/`). The older `TWITCH_ENV_FILE` override still works if `CREDENTIALS_ENV_FILE` is unset.

Non-empty file values take precedence over process environment variables so a refreshed Twitch token remains active on restart. `.env` is ignored by Git. The migration does not remove credentials from older database backups, Git history, or previous container images; rotate any credentials that were exposed there.

### Streamer IDs and broadcast history

The SQLite upgrade does not contact Twitch or remove streamer records, last-seen timestamps, or past broadcasts. It fills missing legacy IDs only when the local broadcast history identifies one account for that login.

New subscriptions are saved by login without a Twitch lookup. Live polling uses IDs where known and logins otherwise. A pending subscription learns its ID only from a matching live response. An offline or missing login remains subscribed. Known accounts are also checked by ID every five minutes for name changes while offline.

Subscriptions stay with the same account when its login changes. Existing broadcast history stays under the recorded login. New broadcasts are grouped by Twitch ID under the current login, without duplicating history across subscriptions to the same account. Broadcasts without a Twitch ID are preserved but aren't assigned to an account by login alone.

Streamer menus prefer the Twitch display name and fall back to the login. The main list shows one row per known Twitch account and lists former names on that row. Renames update the existing profile and preserve the old login and display name together. The history browser uses the recorded display name when available and never substitutes today's name for an older login.

Notification settings and the removal menu show one current entry per account. The bot polls that account by Twitch ID, never by a known former login, and sends at most one alert per chat for it. An alert is enabled if any saved follow for that account enables it. Toggling changes only that option; choosing Unfollow removes that chat's follows for the account, not its profiles or broadcast history.

`temp_stream_info` retains tracking snapshots when a streamer goes offline, is unfollowed, or starts another broadcast. Subscriptions to the same active broadcast share one tracking snapshot. Re-importing legacy tracking data fills missing fields on the existing `streamer_id` instead of inserting another copy. If that snapshot has no broadcast ID, live polling can attach it to the current broadcast when the saved sample times are compatible. The SQLite upgrade also guards against deleting a snapshot or reusing its row for a different broadcast.

## Stack
- Python 3.12
- [aiogram](https://github.com/aiogram/aiogram) for Telegram bot interactions
- SQLAlchemy (or similar, inferred from `models.py`)
- Twitch Helix API

## License
MIT
