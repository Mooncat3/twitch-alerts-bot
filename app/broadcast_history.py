"""Build history menus without rewriting the usernames on stored broadcasts."""

from dataclasses import dataclass

from platforms import TWITCH, normalize_platform, platform_badge
from streamer_view import (
    account_identity, former_login_label, login_history, login_priority, normalize_display_name, streamer_label,
)


def history_group_key(platform, kind, value):
    """Twitch keeps its original key format; other platforms are namespaced to avoid collisions."""
    platform = normalize_platform(platform)
    return f"{kind}:{value}" if platform == TWITCH else f"{kind}:{platform}:{value}"


@dataclass(frozen=True)
class BroadcastGroup:
    key: str
    label: str
    streamer_id: str
    broadcast_ids: tuple[int, ...]
    login_names: dict[str, tuple[str, str | None]]
    platform: str = TWITCH

    @property
    def display_label(self):
        return f"{platform_badge(self.platform)} {self.label}"

    def label_for_broadcast(self, broadcast):
        login = broadcast.channel_name or ""
        _, saved = self.login_names.get(login.lower(), (login, None))
        return normalize_display_name(broadcast.display_name) or saved or login or self.label


def group_broadcasts(streamers, records, *, related_profiles=()):
    """Keep archived logins distinct and show one group for new records per account ID."""
    streamers = list(streamers)
    records = list(records)
    related_profiles = list(related_profiles)
    accounts, profiles = {}, {}
    for streamer in sorted(streamers, key=lambda row: row.id):
        if not streamer.user_id:
            continue
        identity = account_identity(getattr(streamer, "platform", None), streamer.user_id)
        profiles.setdefault(identity, []).append(streamer)
        current = accounts.get(identity)
        if current is None or login_priority(streamer) > login_priority(current):
            accounts[identity] = streamer
    for streamer in related_profiles:
        identity = account_identity(getattr(streamer, "platform", None), streamer.user_id)
        if identity in accounts:
            profiles[identity].append(streamer)
    login_names = {identity: login_history(rows) for identity, rows in profiles.items()}

    buckets = {}
    for record in records:
        # Legacy rows were written before platforms existed, so they are Twitch broadcasts.
        platform = normalize_platform(getattr(record, "platform", None))
        identity = account_identity(platform, record.user_id)
        account = accounts.get(identity)
        if account is None:
            continue
        recorded_login = (record.channel_name or "").lower()
        current_login = account.channel_name if account.login_current is not False else None
        login = (None if record.account_history or (current_login and recorded_login == current_login.lower())
                 else recorded_login)
        buckets.setdefault((identity, login), []).append(record)

    groups = []
    for (identity, login), entries in buckets.items():
        account = accounts[identity]
        names = login_names[identity]
        recorded_login = entries[0].channel_name
        if login is None:
            key = history_group_key(identity[0], "a", identity[1])
            label = streamer_label(account, fallback=recorded_login)
        else:
            key = history_group_key(identity[0], "h", min(record.id for record in entries))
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
        groups.append(BroadcastGroup(key, label, account.id, tuple(unique.values()), names,
                                     normalize_platform(getattr(account, "platform", None))))
    return sorted(groups, key=lambda group: (group.label.lower(), group.key))
