"""Platform API providers. Twitch Helix and Kick Public API share one polling contract."""

from functools import partial

from kick_api import (
    KickTokenProvider, fetch_channels_by_user_id, fetch_channels_by_slug, fetch_livestreams_by_user_id, request_kick,
)
from platforms import KICK, TWITCH, LiveStream, parse_kick_livestream, parse_twitch_stream
from twitch_helix import fetch_live_streams, fetch_live_streams_by_login, fetch_users_by_id


class TwitchProvider:
    platform = TWITCH

    def __init__(self, config, request):
        self.config = config
        self.request = request

    async def fetch_live(self, account_ids=(), logins=()):
        """Return (live streams for known IDs, (lookup login, live stream) pairs, resolved profiles)."""
        by_ids = await fetch_live_streams(self.request, self.config.url_stream, list(account_ids))
        by_logins = await fetch_live_streams_by_login(self.request, self.config.url_stream, list(logins))
        profiles = [(str(record["user_id"]), record["user_login"], record.get("user_name"))
                    for record in [*by_ids, *by_logins]]
        live_by_id = [parse_twitch_stream(record) for record in by_ids]
        live_by_login = []
        for record in by_logins:
            stream = parse_twitch_stream(record)
            live_by_login.append((stream.user_login.lower(), stream))
        return live_by_id, live_by_login, profiles

    async def fetch_profiles(self, account_ids):
        users = await fetch_users_by_id(self.request, self.config.url_users, list(account_ids))
        return [(str(user["id"]), user["login"], user.get("display_name"))
                for user in users if user.get("id") and user.get("login")]


class KickProvider:
    platform = KICK

    def __init__(self, config, request, tokens):
        self.config = config
        self.request = request
        self.tokens = tokens

    @classmethod
    def create(cls, config, session):
        tokens = KickTokenProvider(session, config.url_kick_token, config.kick_params_to_get_token)
        request = partial(request_kick, session, tokens=tokens)
        return cls(config, request, tokens)

    def _url(self, path):
        return f"{self.config.url_kick_api.rstrip('/')}{path}"

    def _sync_config(self):
        if (self.tokens.token_url, self.tokens.params) != (
            self.config.url_kick_token, self.config.kick_params_to_get_token,
        ):
            self.tokens.invalidate()
            self.tokens.token_url = self.config.url_kick_token
            self.tokens.params = self.config.kick_params_to_get_token

    @staticmethod
    def _from_channel(channel):
        """Build live data from a Get Channels payload when the livestreams endpoint omits it."""
        stream = channel.get("stream") or {}
        category = channel.get("category") or {}
        return LiveStream(
            platform=KICK,
            stream_id=str(stream.get("id") or channel.get("broadcaster_user_id") or ""),
            user_id=str(channel.get("broadcaster_user_id") or ""),
            user_login=(channel.get("slug") or "").lower(),
            user_display_name=None,
            title=channel.get("stream_title") or "",
            category=category.get("name") or "",
            viewers=int(stream.get("viewer_count") or 0),
            started_at=stream.get("start_time") or "",
            thumbnail_url=stream.get("thumbnail") or "",
        )

    async def fetch_live(self, account_ids=(), logins=()):
        self._sync_config()
        live_by_id, live_by_login, profiles = [], [], []
        if logins:
            channels = await fetch_channels_by_slug(self.request, self._url("/channels"), list(logins))
            live_by_slug, live_by_user_id = {}, {}
            for channel in channels:
                account_id = channel.get("broadcaster_user_id")
                slug = channel.get("slug")
                if account_id in (None, "") or not slug:
                    continue
                profiles.append((str(account_id), slug.lower(), None))
                if (channel.get("stream") or {}).get("is_live"):
                    live_by_slug[slug.lower()] = self._from_channel(channel)
                    live_by_user_id[str(account_id)] = slug.lower()
            if live_by_slug:
                records = await fetch_livestreams_by_user_id(
                    self.request, self._url("/users/livestreams"),
                    [stream.user_id for stream in live_by_slug.values()],
                )
                for parsed in map(parse_kick_livestream, records):
                    profiles.append((parsed.user_id, parsed.user_login, parsed.user_display_name))
                    if parsed.user_id in live_by_user_id:
                        live_by_slug[live_by_user_id[parsed.user_id]] = parsed
                live_by_login = list(live_by_slug.items())
        if account_ids:
            records = await fetch_livestreams_by_user_id(
                self.request, self._url("/users/livestreams"), list(account_ids),
            )
            for stream in map(parse_kick_livestream, records):
                live_by_id.append(stream)
                if stream.user_login:
                    profiles.append((stream.user_id, stream.user_login, stream.user_display_name))
        return live_by_id, live_by_login, profiles

    async def fetch_profiles(self, account_ids):
        self._sync_config()
        channels = await fetch_channels_by_user_id(self.request, self._url("/channels"), list(account_ids))
        return [(str(channel["broadcaster_user_id"]), channel["slug"].lower(), None)
                for channel in channels if channel.get("broadcaster_user_id") not in (None, "") and channel.get("slug")]
