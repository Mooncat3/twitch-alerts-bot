"""Build history menus without rewriting the usernames on stored broadcasts."""

from dataclasses import dataclass

from streamer_view import former_login_label, login_history, login_priority, normalize_display_name, streamer_label


@dataclass(frozen=True)
class BroadcastGroup:
    key: str
    label: str
    streamer_id: str
    broadcast_ids: tuple[int, ...]
    login_names: dict[str, tuple[str, str | None]]

    def label_for_broadcast(self, broadcast):
        login = broadcast.channel_name or ""
        _, saved = self.login_names.get(login.lower(), (login, None))
        return normalize_display_name(broadcast.display_name) or saved or login or self.label


def group_broadcasts(streamers, records, *, related_profiles=()):
    """Keep archived logins distinct and show one group for new records per Twitch ID."""
    accounts, profiles = {}, {}
    for streamer in sorted(streamers, key=lambda row: row.id):
        if not streamer.user_id:
            continue
        profiles.setdefault(streamer.user_id, []).append(streamer)
        current = accounts.get(streamer.user_id)
        if current is None or login_priority(streamer) > login_priority(current):
            accounts[streamer.user_id] = streamer
    for streamer in related_profiles:
        if streamer.user_id in accounts:
            profiles[streamer.user_id].append(streamer)
    login_names = {user_id: login_history(rows) for user_id, rows in profiles.items()}

    buckets = {}
    for record in records:
        account = accounts.get(record.user_id)
        if account is None:
            continue
        recorded_login = (record.channel_name or "").lower()
        current_login = account.channel_name if account.login_current is not False else None
        login = None if record.account_history or (current_login and recorded_login == current_login.lower()) else recorded_login
        buckets.setdefault((record.user_id, login), []).append(record)

    groups = []
    for (twitch_id, login), entries in buckets.items():
        account = accounts[twitch_id]
        names = login_names[twitch_id]
        recorded_login = entries[0].channel_name
        if login is None:
            key = f"a:{twitch_id}"
            label = streamer_label(account, fallback=recorded_login)
        else:
            key = f"h:{min(record.id for record in entries)}"
            # Older rows may lack a nickname snapshot. Only fall back to a name saved for this login.
            display = next((name for record in reversed(entries)
                            if (name := normalize_display_name(record.display_name))), None)
            if not display:
                _, display = names.get(login, (recorded_login, None))
            label = former_login_label(recorded_login, display) if recorded_login else display or "Unknown login"

        # Retain historical duplicates in storage, but show each broadcast only once per group.
        unique = {}
        for record in entries:
            key_for_record = ("stream", record.stream_id) if record.stream_id else ("row", record.id)
            unique.setdefault(key_for_record, record.id)
        groups.append(BroadcastGroup(key, label, account.id, tuple(unique.values()), names))
    return sorted(groups, key=lambda group: (group.label.lower(), group.key))
