import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kick_api import (
    KickRequestError, KickTokenProvider, fetch_channels_by_slug, fetch_channels_by_user_id,
    fetch_livestreams_by_user_id, fetch_users_by_id, request_kick,
)
from platforms import (
    KICK, TWITCH, filter_channel_logins, live_to_stream_object, parse_kick_livestream, parse_twitch_stream,
)


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, loads=None):
        if isinstance(self._payload, Exception):
            raise self._payload
        return loads(self._payload) if loads and not isinstance(self._payload, dict) else self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, data=None, **kwargs):
        self.calls.append(("POST", url, data, kwargs))
        return self._next()

    def get(self, url, params=None, headers=None, **kwargs):
        self.calls.append(("GET", url, params, headers))
        return self._next()

    def _next(self):
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class KickApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_is_cached_until_expiry_and_uses_client_credentials(self):
        session = FakeSession([
            FakeResponse(200, {"access_token": "first", "expires_in": 3600, "token_type": "Bearer"}),
            FakeResponse(200, {"access_token": "second", "expires_in": 3600}),
        ])
        now = [1000]
        tokens = KickTokenProvider(session, "https://id.kick.com/oauth/token",
                                   {"client_id": "id", "client_secret": "secret", "grant_type": "client_credentials"},
                                   clock=lambda: now[0])
        self.assertEqual(await tokens.get_token(), "first")
        now[0] += 3000
        self.assertEqual(await tokens.get_token(), "first")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][2], {"client_id": "id", "client_secret": "secret",
                                               "grant_type": "client_credentials"})
        now[0] += 600
        self.assertEqual(await tokens.get_token(), "second")

    async def test_missing_credentials_raise_without_request(self):
        session = FakeSession([])
        tokens = KickTokenProvider(session, "url", {"client_id": "", "client_secret": "", "grant_type": "client_credentials"})
        with self.assertRaises(KickRequestError):
            await tokens.get_token()
        self.assertEqual(session.calls, [])

    async def test_401_refreshes_once_and_retries_with_new_bearer(self):
        session = FakeSession([
            FakeResponse(200, {"access_token": "old", "expires_in": 3600}),
            FakeResponse(401, {}),
            FakeResponse(200, {"access_token": "new", "expires_in": 3600}),
            FakeResponse(200, {"data": [{"id": 1}]}),
        ])
        tokens = KickTokenProvider(session, "token-url", {"client_id": "i", "client_secret": "s"})
        data = await request_kick(session, "https://api.kick.com/public/v1/users/livestreams", {"user_id": ["1"]}, tokens)
        self.assertEqual(data, [{"id": 1}])
        self.assertEqual(session.calls[3][3], {"Authorization": "Bearer new"})

    async def test_batches_split_at_api_limits(self):
        calls = []

        async def request(url, params):
            calls.append((url, params))
            return []

        await fetch_channels_by_slug(request, "channels", [f"slug{n}" for n in range(51)] + ["x" * 26])
        await fetch_channels_by_user_id(request, "channels", [str(n) for n in range(1, 52)])
        await fetch_livestreams_by_user_id(request, "live", [str(n) for n in range(1, 102)])
        await fetch_users_by_id(request, "users", [str(n) for n in range(1, 52)])
        self.assertEqual(len(calls[0][1]["slug"]), 50)
        self.assertEqual(calls[1][1]["slug"], ["slug50"])
        self.assertEqual(len(calls[2][1]["broadcaster_user_id"]), 50)
        self.assertEqual(calls[3][1]["broadcaster_user_id"], ["51"])
        self.assertEqual(len(calls[4][1]["user_id"]), 100)
        self.assertEqual(calls[5][1]["user_id"], ["101"])
        self.assertEqual(len(calls[6][1]["id"]), 50)
        self.assertEqual(calls[7][1]["id"], ["51"])


class PlatformParsingTests(unittest.TestCase):
    def test_kick_livestream_normalizes_to_stream_object(self):
        live = parse_kick_livestream({
            "id": "stream-uuid", "title": "Playing <games> & more", "viewer_count": 1500,
            "started_at": "2025-03-01T12:00:00Z", "thumbnail": "https://cdn.kick.com/thumb.jpg",
            "category": {"id": 5, "name": "Just Chatting"}, "channel": {"slug": "Streamer_One"},
            "broadcaster_user": {"id": 42, "username": "StreamerOne"},
        })
        stream = live_to_stream_object(live)
        self.assertEqual((stream.platform, stream.stream_id, stream.user_id, stream.user_login), ("kick", "stream-uuid", "42", "streamer_one"))
        self.assertEqual(stream.title, "Playing &lt;games&gt; &amp; more")
        self.assertEqual((stream.category, stream.viewers_int, stream.viewers_str), ("Just Chatting", 1500, "1 500"))
        self.assertEqual(stream.thumbnail_url, "https://cdn.kick.com/thumb.jpg")
        self.assertEqual(stream.timestamp_start, 1740830400)

    def test_twitch_livestream_parsing_is_unchanged(self):
        stream = live_to_stream_object(parse_twitch_stream({
            "id": "1", "user_id": "42", "user_login": "login", "user_name": "Display",
            "title": "Title", "game_name": "", "viewer_count": 9,
            "started_at": "2025-03-01T12:00:00Z",
            "thumbnail_url": "https://cdn.twitch.com/{width}x{height}.jpg",
        }))
        self.assertEqual((stream.platform, stream.category, stream.thumbnail_url, stream.user_display_name),
                         ("twitch", "Uncategorized", "https://cdn.twitch.com/1280x720.jpg", "Display"))

    def test_kick_slugs_allow_hyphens_while_twitch_logins_do_not(self):
        self.assertEqual(filter_channel_logins(["valid_slug", "valid-slug", "bad slug", "waytoolongusernameover25chars"], r"^[a-zA-Z0-9_-]{1,25}$"),
                         ["valid_slug", "valid-slug"])

    def test_only_non_kick_previews_get_a_cache_buster_query(self):
        from platforms import KICK, TWITCH, is_kick_url, preview_needs_cache_bust
        self.assertTrue(is_kick_url("https://web.kick.com/api/v1/channels/1/thumbnail.jpeg"))
        self.assertTrue(is_kick_url("https://kick.com/thumb.jpg"))
        self.assertFalse(is_kick_url("https://static-cdn.jtvnw.net/previews-ttv/live_user_x-1280x720.jpg"))
        self.assertFalse(preview_needs_cache_bust("https://web.kick.com/api/v1/channels/1/thumbnail.jpeg"))
        self.assertFalse(preview_needs_cache_bust("https://example.com/thumb.jpg", KICK))
        self.assertTrue(preview_needs_cache_bust("https://static-cdn.jtvnw.net/previews-ttv/live_user_x-1280x720.jpg"))
        self.assertTrue(preview_needs_cache_bust("https://example.com/thumb.jpg", TWITCH))
        self.assertTrue(preview_needs_cache_bust("https://example.com/thumb.jpg", None))


if __name__ == "__main__":
    unittest.main()
