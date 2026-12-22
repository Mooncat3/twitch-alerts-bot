"""Platform-independent stream data and helpers for Twitch and Kick."""

import html
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import iso8601

TWITCH = "twitch"
KICK = "kick"
PLATFORMS = (TWITCH, KICK)

PLATFORM_BADGES = {
    TWITCH: "🟣",
    KICK: "🟢",
}

DEFAULT_USER_PATTERNS = {
    TWITCH: r"^[a-zA-Z0-9_]{1,25}$",
    KICK: r"^[a-zA-Z0-9_-]{1,25}$",
}

PROFILE_URLS = {
    TWITCH: "https://twitch.tv/{}",
    KICK: "https://kick.com/{}",
}


def normalize_platform(value):
    if isinstance(value, str):
        value = value.strip().lower()
        if value in PLATFORMS:
            return value
    return TWITCH


def streamer_platform(obj):
    """Platform of a streamer/stream/record; legacy objects without one are Twitch."""
    return normalize_platform(getattr(obj, "platform", None))


def platform_badge(platform):
    return PLATFORM_BADGES[normalize_platform(platform)]


def platform_profile_url(platform, login):
    return PROFILE_URLS[normalize_platform(platform)].format(login)


def vod_url(platform, vod_id, channel=None):
    """Public watch URL for a VOD. Kick includes the channel slug in the path."""
    if normalize_platform(platform) == KICK:
        if not channel:
            return None
        return f"{platform_profile_url(KICK, channel)}/videos/{vod_id}"
    return f"https://twitch.tv/videos/{vod_id}"


def channel_link_html(platform, login, label, *, online_marker=""):
    """Channel link with the platform badge inside the anchor so the badge is clickable too."""
    title = f"<b>{online_marker}{platform_badge(platform)} {_escape(label)}</b>"
    if login:
        return f"<a href='{platform_profile_url(platform, login)}'>{title}</a>"
    return title


def is_kick_url(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "kick.com" or host.endswith(".kick.com")


def preview_needs_cache_bust(url, platform=None):
    """Twitch previews accept an extra cache-buster query; Kick's thumbnail endpoint rejects unknown params."""
    if platform is not None:
        return normalize_platform(platform) != KICK
    return not is_kick_url(url)


def filter_channel_logins(channels, pattern):
    return [channel for channel in channels if re.fullmatch(pattern, channel) is not None]


def platform_account_key(platform, user_id):
    return normalize_platform(platform), user_id


def format_number(number, separator=" "):
    number = str(number)
    result = ""
    for i, digit in enumerate(number[::-1]):
        if i % 3 == 0:
            result += separator
        result += digit
    return result[::-1][:-1]


class StreamObject:
    def __init__(self, online=False, timestamp_start=0, title="",
                 category="", viewers_str="", viewers_int=0, thumbnail_url="",
                 stream_id="", user_id="", user_login="", user_display_name=None,
                 platform=TWITCH):
        self.online = online
        self.timestamp_start = timestamp_start
        self.title = title
        self.category = category
        self.viewers_str = viewers_str
        self.viewers_int = viewers_int
        self.thumbnail_url = thumbnail_url
        self.stream_id = stream_id
        self.user_id = user_id
        self.user_login = user_login
        self.user_display_name = user_display_name
        self.platform = normalize_platform(platform)
        self.tracking_streamer_ids = ()


@dataclass(frozen=True)
class LiveStream:
    """Normalized live stream data before HTML formatting."""
    platform: str
    stream_id: str
    user_id: str
    user_login: str
    user_display_name: str | None
    title: str
    category: str
    viewers: int
    started_at: str
    thumbnail_url: str


def _normalize_display_name(value):
    return (value.strip() or None) if isinstance(value, str) else None


def _escape(value):
    return html.escape(str(value or ""), quote=False)


def _parse_started_at(value):
    if not value:
        return 0
    try:
        return round(iso8601.parse_date(value).timestamp())
    except (iso8601.ParseError, ValueError, TypeError):
        return 0


def parse_twitch_stream(channel_data):
    viewers = int(channel_data.get("viewer_count") or 0)
    return LiveStream(
        platform=TWITCH,
        stream_id=str(channel_data["id"]),
        user_id=str(channel_data["user_id"]),
        user_login=channel_data["user_login"],
        user_display_name=_normalize_display_name(channel_data.get("user_name")),
        title=channel_data.get("title") or "",
        category=channel_data.get("game_name") or "",
        viewers=viewers,
        started_at=channel_data.get("started_at") or "",
        thumbnail_url=(channel_data.get("thumbnail_url") or "").replace("{width}", "1280").replace("{height}", "720"),
    )


def parse_kick_livestream(record):
    """Parse an item from GET /public/v1/users/livestreams."""
    broadcaster = record.get("broadcaster_user") or {}
    channel = record.get("channel") or {}
    category = record.get("category") or {}
    return LiveStream(
        platform=KICK,
        stream_id=str(record.get("id") or ""),
        user_id=str(broadcaster.get("id") or ""),
        user_login=(channel.get("slug") or "").lower(),
        user_display_name=_normalize_display_name(broadcaster.get("username")),
        title=record.get("title") or "",
        category=category.get("name") or "",
        viewers=int(record.get("viewer_count") or 0),
        started_at=record.get("started_at") or "",
        thumbnail_url=record.get("thumbnail") or "",
    )


def live_to_stream_object(live):
    viewers = live.viewers
    return StreamObject(
        online=True,
        timestamp_start=_parse_started_at(live.started_at),
        title=_escape(live.title),
        category=_escape(live.category) or "Uncategorized",
        viewers_str=format_number(viewers),
        viewers_int=viewers,
        thumbnail_url=live.thumbnail_url,
        stream_id=live.stream_id,
        user_id=live.user_id,
        user_login=live.user_login,
        user_display_name=_normalize_display_name(live.user_display_name),
        platform=live.platform,
    )
