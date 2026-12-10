"""Match retained tracking rows and backfill their missing fields."""

from streamer_view import display_name_for_login


def choose_tracking_snapshot(rows, *, stream_id=None, started_at=0):
    if not stream_id:
        # Older imports contain one current snapshot per local streamer, with no Twitch broadcast ID.
        return max(rows, key=lambda row: row.id, default=None)

    def coverage(row):
        return bool(row.is_full), (row.viewers_data or {}).get("count") or 0, -row.id

    rows = list(rows)
    exact = [row for row in rows if row.stream_id == stream_id]
    if exact:
        return max(exact, key=coverage)

    def is_compatible(row):
        if row.stream_id:
            return False
        # An unbound legacy row with samples before this stream cannot belong to it.
        return not any(
            0 < timestamp < started_at
            for entry in row.category_history or [] if isinstance(entry, dict)
            for timestamp in entry.values() if isinstance(timestamp, (int, float))
        )

    return max((row for row in rows if is_compatible(row)), key=coverage, default=None)


def fill_missing_tracking(row, *, stream_id=None, user_login=None, display_name=None, is_full=None,
                          viewers_data=None, title_history=None, category_history=None):
    """Enrich a matching snapshot without replacing recorded metadata or samples."""
    if stream_id:
        if row.stream_id and row.stream_id != stream_id:
            raise ValueError("Cannot assign a tracking snapshot to a different broadcast")
        if not row.stream_id:
            row.stream_id = stream_id
    if not row.user_login and user_login:
        row.user_login = user_login
    if not row.display_name:
        name = display_name_for_login(row.user_login, user_login, display_name)
        if name:
            row.display_name = name
    if row.is_full is None and is_full is not None:
        row.is_full = is_full
    if not row.title_history and title_history:
        row.title_history = title_history
    if not row.category_history and category_history:
        row.category_history = category_history
    saved = row.viewers_data or {}
    missing = {key: value for key, value in (viewers_data or {}).items() if saved.get(key) is None and value is not None}
    if missing:
        row.viewers_data = {**saved, **missing}
