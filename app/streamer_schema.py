"""SQLite upgrade for stable streamer identities; broadcast names are snapshots."""

import json
from types import SimpleNamespace

from streamer_view import remember_previous_login


PENDING_STREAMER_PREFIX = "login:"


def _detach_broadcast_login(execute):
    # A recycled login must never attach an old broadcast to a different account.
    if not any(row[2] == "streamers" and row[3] == "channel_name"
               for row in execute("PRAGMA foreign_key_list(past_broadcasts)")):
        return
    columns = (
        "id, channel_name, start_time, end_time, is_full, stream_id, user_id, "
        "avg_viewers, max_viewers, vod_id, title_history, category_history"
    )
    available = {row[1] for row in execute("PRAGMA table_info(past_broadcasts)")}
    required = set(columns.split(", "))
    optional = {"account_history": "BOOLEAN", "display_name": "VARCHAR"}
    if not required <= available or available - required - optional.keys():
        raise RuntimeError("Unexpected past_broadcasts schema; the streamer migration was not applied.")
    extensions = ""
    for column, sql_type in optional.items():
        if column in available:
            columns += f", {column}"
            extensions += f", {column} {sql_type}"
    schema_objects = execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = 'past_broadcasts' "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL",
    ).fetchall()
    execute(f"""
        CREATE TABLE past_broadcasts_new (
            id INTEGER PRIMARY KEY, channel_name VARCHAR, start_time DATETIME, end_time DATETIME,
            is_full BOOLEAN, stream_id VARCHAR, user_id VARCHAR, avg_viewers INTEGER, max_viewers INTEGER,
            vod_id VARCHAR, title_history JSON, category_history JSON{extensions}
        )
    """)
    # SQLite must rebuild this legacy table to remove the FK. Copy every row unchanged in the same transaction.
    execute(f"INSERT INTO past_broadcasts_new ({columns}) SELECT {columns} FROM past_broadcasts")
    execute("DROP TABLE past_broadcasts")
    execute("ALTER TABLE past_broadcasts_new RENAME TO past_broadcasts")
    for (sql,) in schema_objects:
        execute(sql)


def _recover_archived_names(execute):
    # Recover aliases from the archive's actual login and nickname, never from today's profile name.
    observed = {}
    for twitch_id, login, display in execute("""
        SELECT user_id, channel_name, display_name FROM past_broadcasts
        WHERE platform = 'twitch'
          AND user_id IN (SELECT user_id FROM streamers WHERE platform = 'twitch' AND user_id <> '')
          AND channel_name <> ''
        GROUP BY user_id, channel_name, display_name ORDER BY MIN(id)
    """):
        observed.setdefault(twitch_id, []).append((login, display))
    if not observed:
        return

    for row_id, twitch_id, current, raw_logins, raw_names in execute("""
        SELECT id, user_id, channel_name, previous_logins, previous_display_names FROM streamers
        WHERE platform = 'twitch' AND user_id IS NOT NULL AND user_id <> ''
    """).fetchall():
        if twitch_id not in observed:
            continue
        try:
            logins = json.loads(raw_logins or "null")
            names = json.loads(raw_names or "null")
        except (ValueError, TypeError):
            continue
        if logins is not None and (not isinstance(logins, list) or not all(isinstance(name, str) for name in logins)):
            continue
        if names is not None and not isinstance(names, dict):
            continue
        profile = SimpleNamespace(previous_logins=logins, previous_display_names=names)
        for login, display in observed[twitch_id]:
            if (current or "").lower() != login.lower():
                remember_previous_login(profile, login, display)
        if (profile.previous_logins, profile.previous_display_names) != (logins, names):
            execute("UPDATE streamers SET previous_logins = ?, previous_display_names = ? WHERE id = ?", (
                json.dumps(profile.previous_logins), json.dumps(profile.previous_display_names), row_id,
            ))


def migrate_streamer_schema(execute):
    """Upgrade in the caller's transaction. Accepts SQLite execute or SQLAlchemy exec_driver_sql."""
    execute("BEGIN IMMEDIATE")
    _detach_broadcast_login(execute)
    history_columns = {row[1] for row in execute("PRAGMA table_info(past_broadcasts)")}
    for column, sql_type in (("account_history", "BOOLEAN"), ("display_name", "VARCHAR"), ("platform", "VARCHAR DEFAULT 'twitch'")):
        if column not in history_columns:
            execute(f"ALTER TABLE past_broadcasts ADD COLUMN {column} {sql_type}")
    # Existing history predates Kick support, so every stored broadcast is a Twitch broadcast.
    execute("UPDATE past_broadcasts SET platform = 'twitch' WHERE platform IS NULL OR platform = ''")
    columns = {row[1] for row in execute("PRAGMA table_info(streamers)")}
    if "id" not in columns:
        # Keep existing references intact: their old login becomes a stable local key.
        execute("ALTER TABLE streamers RENAME COLUMN channel_name TO id")
        execute("ALTER TABLE streamers ADD COLUMN channel_name VARCHAR")
        execute("UPDATE streamers SET channel_name = id")
    for column, sql_type in (("user_id", "VARCHAR"), ("previous_logins", "JSON"),
                             ("previous_display_names", "JSON"), ("login_current", "BOOLEAN"),
                             ("platform", "VARCHAR DEFAULT 'twitch'")):
        if column not in columns:
            execute(f"ALTER TABLE streamers ADD COLUMN {column} {sql_type}")
    execute("UPDATE streamers SET platform = 'twitch' WHERE platform IS NULL OR platform = ''")

    for table in ("user_following", "temp_stream_info"):
        if any(row[1] == "channel_name" for row in execute(f"PRAGMA table_info({table})")):
            execute(f"ALTER TABLE {table} RENAME COLUMN channel_name TO streamer_id")
            # Subscriptions could exist before a streamer's first live poll.
            execute(f"""
                INSERT OR IGNORE INTO streamers (id, channel_name)
                SELECT streamer_id, streamer_id FROM {table}
                WHERE streamer_id IS NOT NULL AND streamer_id <> ''
            """)

    temp_columns = {row[1] for row in execute("PRAGMA table_info(temp_stream_info)")}
    for column in ("stream_id", "user_login", "display_name"):
        if column not in temp_columns:
            execute(f"ALTER TABLE temp_stream_info ADD COLUMN {column} VARCHAR")
    if "platform" not in temp_columns:
        execute("ALTER TABLE temp_stream_info ADD COLUMN platform VARCHAR DEFAULT 'twitch'")
    # Tracking snapshots are keyed by the local streamer row, so derive the platform from it when known.
    execute("""
        UPDATE temp_stream_info
        SET platform = COALESCE(
            (SELECT platform FROM streamers WHERE streamers.id = temp_stream_info.streamer_id),
            'twitch'
        )
        WHERE platform IS NULL OR platform = ''
    """)

    execute("CREATE INDEX IF NOT EXISTS ix_streamers_channel_name ON streamers (channel_name)")
    execute("CREATE INDEX IF NOT EXISTS ix_streamers_platform ON streamers (platform)")
    execute("CREATE INDEX IF NOT EXISTS ix_past_broadcasts_platform ON past_broadcasts (platform)")
    # Multiple preserved aliases may refer to the same Twitch account.
    if any(row[1] == "ix_streamers_user_id" and row[2] for row in execute("PRAGMA index_list(streamers)")):
        execute("DROP INDEX ix_streamers_user_id")
    execute("CREATE INDEX IF NOT EXISTS ix_streamers_user_id ON streamers (user_id)")
    execute("CREATE INDEX IF NOT EXISTS ix_past_broadcasts_user_id ON past_broadcasts (user_id)")
    execute("CREATE INDEX IF NOT EXISTS ix_broadcast_login ON past_broadcasts (channel_name COLLATE NOCASE)")
    execute("CREATE INDEX IF NOT EXISTS ix_temp_stream_info_stream_id ON temp_stream_info (stream_id)")
    execute("CREATE INDEX IF NOT EXISTS ix_temp_stream_info_streamer_id ON temp_stream_info (streamer_id)")
    # Guard against a stale or future cleanup path discarding retained samples.
    execute("""
        CREATE TRIGGER IF NOT EXISTS protect_temp_stream_info_delete
        BEFORE DELETE ON temp_stream_info
        BEGIN
            SELECT RAISE(ABORT, 'temp_stream_info snapshots are retained');
        END
    """)
    execute("""
        CREATE TRIGGER IF NOT EXISTS protect_temp_stream_info_broadcast
        BEFORE UPDATE OF stream_id ON temp_stream_info
        WHEN OLD.stream_id IS NOT NULL AND OLD.stream_id <> '' AND NEW.stream_id IS NOT OLD.stream_id
        BEGIN
            SELECT RAISE(ABORT, 'a temp_stream_info snapshot cannot be reused for another broadcast');
        END
    """)

    # Backfill only from local history. Keep each alias and its original last_seen.
    candidates = execute("""
        SELECT s.id, MIN(p.user_id)
        FROM streamers s JOIN past_broadcasts p ON p.channel_name COLLATE NOCASE = s.channel_name
        WHERE (s.user_id IS NULL OR s.user_id = '') AND s.id NOT LIKE ?
          AND COALESCE(s.platform, 'twitch') = COALESCE(p.platform, 'twitch')
          AND p.user_id IS NOT NULL AND p.user_id <> ''
        GROUP BY s.id HAVING COUNT(DISTINCT p.user_id) = 1
    """, (f"{PENDING_STREAMER_PREFIX}%",)).fetchall()
    for streamer_id, user_id in candidates:
        execute("UPDATE streamers SET user_id = ? WHERE id = ?", (user_id, streamer_id))
    _recover_archived_names(execute)
