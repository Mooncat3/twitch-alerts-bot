"""Shared streamer names and grouping for the bot's menus."""

from dataclasses import dataclass
from datetime import datetime

from platforms import KICK, TWITCH, normalize_platform, platform_account_key, platform_badge


def normalize_display_name(value):
    return (value.strip() or None) if isinstance(value, str) else None


def streamer_label(streamer, fallback=None, *, badge=False):
    label = normalize_display_name(streamer.display_name) or streamer.channel_name or fallback or streamer.id
    if not badge:
        return label
    return f"{platform_badge(getattr(streamer, 'platform', None))} {label}"


def format_tracked_channels(counts):
    """Render the tracked-channel total and its Twitch/Kick breakdown for the /stats message."""
    total = counts.get(TWITCH, 0) + counts.get(KICK, 0)
    return (f"{total}\n\n"
            f"{platform_badge(TWITCH)} Twitch: {counts.get(TWITCH, 0)}\n"
            f"{platform_badge(KICK)} Kick: {counts.get(KICK, 0)}")


def remember_previous_login(streamer, login, display_name):
    if not login:
        return
    key = login.lower()
    previous = streamer.previous_logins or []
    if not any(name.lower() == key for name in previous):
        streamer.previous_logins = [*previous, login]
    names = streamer.previous_display_names or {}
    display_name = normalize_display_name(display_name)
    if display_name and not names.get(key):
        streamer.previous_display_names = {**names, key: display_name}


def apply_streamer_name(streamer, login, display_name):
    old_login = streamer.channel_name
    new_display = normalize_display_name(display_name)
    if not old_login or old_login.lower() != login.lower():
        remember_previous_login(streamer, old_login, streamer.display_name)
        streamer.display_name = new_display  # Never carry the old nickname onto a new login.
    elif new_display:
        streamer.display_name = new_display
    streamer.channel_name = login


def login_history(profiles):
    """Collect name pairs only for profiles already known to be the same account."""
    names = {}

    def add(login, display_name):
        if login:
            key = login.lower()
            old_login, saved = names.get(key, (login, None))
            names[key] = (old_login, saved or normalize_display_name(display_name))

    for profile in profiles:
        display_names = getattr(profile, "previous_display_names", None) or {}
        for login in getattr(profile, "previous_logins", None) or []:
            add(login, display_names.get(login.lower()))
    for profile in profiles:
        add(profile.channel_name, profile.display_name)
    return names


def display_name_for_login(login, name_login, display_name):
    if login and name_login and login.lower() == name_login.lower():
        return normalize_display_name(display_name)
    return None


def former_login_label(login, display_name):
    if display_name and display_name.lower() != login.lower():
        return f"{display_name} ({login})"
    return display_name or login


def login_priority(streamer):
    return (
        bool(streamer.channel_name) and streamer.login_current is not False,
        streamer.login_current is True,
        bool(normalize_display_name(streamer.display_name)),
    )


def streamer_account_key(streamer):
    platform = normalize_platform(getattr(streamer, "platform", None))
    if streamer.user_id:
        return platform_account_key(platform, streamer.user_id)
    if streamer.channel_name:
        return platform, "login", streamer.channel_name.lower()
    return platform, "local", streamer.id


def account_identity(platform, user_id):
    """Hashable key for one account on one platform (same IDs may exist on two platforms)."""
    return platform_account_key(normalize_platform(platform), user_id)


@dataclass(frozen=True)
class CurrentStreamerGroup:
    profile: object
    streamer_ids: tuple[str, ...]


def current_streamer_groups(followed, known_profiles=()):
    """Use current profiles for live actions, without deleting the archived aliases."""
    followed = list(followed)
    accounts = {}
    for row in [*known_profiles, *followed]:
        if row.user_id:
            accounts.setdefault(account_identity(getattr(row, "platform", None), row.user_id), {})[row.id] = row

    profiles, former_logins = {}, {}
    for account_id, rows in accounts.items():
        platform = account_id[0]
        former = set()
        for row in rows.values():
            login = (row.channel_name or "").lower()
            former.update(name.lower() for name in (row.previous_logins or ()) if name.lower() != login)
            if login and row.login_current is False:
                former.add(login)
        eligible = sorted((row for row in rows.values() if row.login_current is not False), key=lambda row: row.id)
        if eligible:
            def priority(row):
                usable, verified, named = login_priority(row)
                return usable, verified, (row.channel_name or "").lower() not in former, named

            profile = profiles[account_id] = max(eligible, key=priority)
            if profile.login_current is True and profile.channel_name:
                current = profile.channel_name.lower()
                former.update(row.channel_name.lower() for row in rows.values()
                              if row.channel_name and row.channel_name.lower() != current)
                former.discard(current)
        former_logins.setdefault(platform, set()).update(former)

    groups = {}
    for row in sorted(followed, key=lambda profile: profile.id):
        platform = normalize_platform(getattr(row, "platform", None))
        if not row.user_id and (row.login_current is False or not row.channel_name
                                or row.channel_name.lower() in former_logins.get(platform, ())):
            continue
        groups.setdefault(streamer_account_key(row), []).append(row)

    active = []
    for members in groups.values():
        account_id = members[0].user_id
        if account_id:
            identity = account_identity(getattr(members[0], "platform", None), account_id)
            profile = profiles.get(identity)
            ids = tuple(sorted(accounts[identity]))
        else:
            profile = max(members, key=login_priority)
            ids = tuple(row.id for row in members)
        if profile is not None:
            active.append(CurrentStreamerGroup(profile, ids))
    active.sort(key=lambda group: (streamer_label(group.profile).casefold(), group.profile.id))
    return active


@dataclass(frozen=True)
class MainListEntry:
    profile_id: str
    status_id: str
    former_names: tuple[str, ...] = ()
    platform: str = "twitch"


def main_list_entries(streamers, streams, *, related_profiles=()):
    groups, related = {}, {}
    for streamer in sorted(streamers, key=lambda row: row.id):
        groups.setdefault(streamer_account_key(streamer), []).append(streamer)
    for profile in related_profiles:
        if profile.user_id:
            related.setdefault(account_identity(getattr(profile, "platform", None), profile.user_id), []).append(profile)

    def status_priority(streamer):
        state = streams.get(streamer.id)
        seen = streamer.last_seen or datetime.min
        return bool(state and state.online), state is not None, seen.replace(tzinfo=None)

    entries = []
    for aliases in groups.values():
        identity = account_identity(getattr(aliases[0], "platform", None), aliases[0].user_id)
        profiles = sorted([*aliases, *related.get(identity, ())], key=lambda row: row.id)
        profile = max(profiles, key=login_priority)
        status = max(profiles, key=status_priority)
        names = login_history(profiles)
        current_login = (profile.channel_name or "").lower()
        former = tuple(former_login_label(login, display) for key, (login, display) in names.items()
                       if key != current_login)
        entries.append(MainListEntry(profile.id, status.id, former,
                                     normalize_platform(getattr(profile, "platform", None))))
    return entries


def alert_mask(value):
    return 2 if value is None else int(value)


@dataclass(frozen=True)
class NotificationGroup:
    streamer_id: str
    label: str
    follows: tuple
    platform: str = "twitch"

    @property
    def display_label(self):
        return f"{platform_badge(self.platform)} {self.label}"

    @property
    def alert_settings(self):
        enabled = 0
        for follow in self.follows:
            enabled |= alert_mask(follow.alert_settings)
        return enabled

    def toggle(self, index, width):
        if not 0 <= index < width:
            return False
        bit = 1 << (width - index - 1)
        enable = not (self.alert_settings & bit)
        for follow in self.follows:
            current = alert_mask(follow.alert_settings)
            follow.alert_settings = (current | bit) if enable else (current & ~bit)
        return True


def notification_groups(pairs):
    groups = {}
    for streamer, follow in pairs:
        groups.setdefault(streamer_account_key(streamer), []).append((streamer, follow))
    result = []
    for aliases in groups.values():
        profile = max((streamer for streamer, _ in aliases), key=login_priority)
        result.append(NotificationGroup(profile.id, streamer_label(profile), tuple(follow for _, follow in aliases),
                                        normalize_platform(getattr(profile, "platform", None))))
    return sorted(result, key=lambda group: (group.label.casefold(), group.streamer_id))
