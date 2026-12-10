"""SQLite upgrade for stable streamer identities; broadcast names are snapshots."""


def merge_streamer_alias(execute, source, target):
    """Merge local records only after both have been matched to the same Twitch ID."""
    for follow_id, user_id, settings in execute(
        "SELECT id, user_id, alert_settings FROM user_following WHERE streamer_id = ?", (source,),
    ).fetchall():
        existing = execute(
            "SELECT id FROM user_following WHERE streamer_id = ? AND user_id IS ? LIMIT 1",
            (target, user_id),
        ).fetchone()
        if existing:
            execute(
                "UPDATE user_following SET alert_settings = COALESCE(alert_settings, 2) | COALESCE(?, 2) WHERE id = ?",
                (settings, existing[0]),
            )
            execute("DELETE FROM user_following WHERE id = ?", (follow_id,))
        else:
            execute("UPDATE user_following SET streamer_id = ? WHERE id = ?", (target, follow_id))

    if execute("SELECT 1 FROM temp_stream_info WHERE streamer_id = ? LIMIT 1", (target,)).fetchone():
        execute("DELETE FROM temp_stream_info WHERE streamer_id = ?", (source,))
    else:
        execute("UPDATE temp_stream_info SET streamer_id = ? WHERE streamer_id = ?", (target, source))
    execute(
        "UPDATE streamers SET last_seen = (SELECT MAX(last_seen) FROM streamers WHERE id IN (?, ?)) WHERE id = ?",
        (source, target, target),
    )
    execute("DELETE FROM streamers WHERE id = ?", (source,))


def _detach_broadcast_login(execute):
    # A recycled login must never attach an old broadcast to a different account.
    if not any(row[2] == "streamers" and row[3] == "channel_name"
               for row in execute("PRAGMA foreign_key_list(past_broadcasts)")):
        return
    columns = (
        "id, channel_name, start_time, end_time, is_full, stream_id, user_id, "
        "avg_viewers, max_viewers, vod_id, title_history, category_history"
    )
    if {row[1] for row in execute("PRAGMA table_info(past_broadcasts)")} != set(columns.split(", ")):
        raise RuntimeError("Unexpected past_broadcasts schema; the streamer migration was not applied.")
    schema_objects = execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = 'past_broadcasts' "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL",
    ).fetchall()
    execute("""
        CREATE TABLE past_broadcasts_new (
            id INTEGER PRIMARY KEY, channel_name VARCHAR, start_time DATETIME, end_time DATETIME,
            is_full BOOLEAN, stream_id VARCHAR, user_id VARCHAR, avg_viewers INTEGER, max_viewers INTEGER,
            vod_id VARCHAR, title_history JSON, category_history JSON
        )
    """)
    execute(f"INSERT INTO past_broadcasts_new ({columns}) SELECT {columns} FROM past_broadcasts")
    execute("DROP TABLE past_broadcasts")
    execute("ALTER TABLE past_broadcasts_new RENAME TO past_broadcasts")
    for (sql,) in schema_objects:
        execute(sql)


def migrate_streamer_schema(execute):
    """Upgrade in the caller's transaction. Accepts SQLite execute or SQLAlchemy exec_driver_sql."""
    execute("BEGIN IMMEDIATE")
    _detach_broadcast_login(execute)
    columns = {row[1] for row in execute("PRAGMA table_info(streamers)")}
    if "id" not in columns:
        # Keep existing references intact: their old login becomes a stable local key.
        execute("ALTER TABLE streamers RENAME COLUMN channel_name TO id")
        execute("ALTER TABLE streamers ADD COLUMN channel_name VARCHAR")
        execute("UPDATE streamers SET channel_name = id")
    if "user_id" not in columns:
        execute("ALTER TABLE streamers ADD COLUMN user_id VARCHAR")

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
    for column in ("stream_id", "user_login"):
        if column not in temp_columns:
            execute(f"ALTER TABLE temp_stream_info ADD COLUMN {column} VARCHAR")

    execute("UPDATE streamers SET user_id = NULL WHERE user_id = ''")
    execute("CREATE INDEX IF NOT EXISTS ix_streamers_channel_name ON streamers (channel_name)")
    execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_streamers_user_id ON streamers (user_id)")
    execute("CREATE INDEX IF NOT EXISTS ix_past_broadcasts_user_id ON past_broadcasts (user_id)")
    execute("CREATE INDEX IF NOT EXISTS ix_broadcast_login ON past_broadcasts (channel_name COLLATE NOCASE)")
    if not execute("SELECT 1 FROM streamers WHERE user_id IS NULL LIMIT 1").fetchone():
        return

    # Prefer previously recorded IDs to looking up logins that may now belong to someone else.
    candidates = execute("""
        SELECT s.id, MIN(p.user_id)
        FROM streamers s JOIN past_broadcasts p ON p.channel_name COLLATE NOCASE = s.channel_name
        WHERE s.user_id IS NULL AND p.user_id IS NOT NULL AND p.user_id <> ''
        GROUP BY s.id HAVING COUNT(DISTINCT p.user_id) = 1
        ORDER BY MAX(p.start_time) DESC, s.id
    """).fetchall()
    for streamer_id, user_id in candidates:
        existing = execute("SELECT id FROM streamers WHERE user_id = ?", (user_id,)).fetchone()
        if existing:
            merge_streamer_alias(execute, streamer_id, existing[0])
        else:
            execute("UPDATE streamers SET user_id = ? WHERE id = ?", (user_id, streamer_id))
