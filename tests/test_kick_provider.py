import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kick_api import KickRequestError
from platform_providers import KickProvider
from platforms import KICK


class FakeTokens:
    def __init__(self, config):
        self.token_url = config.url_kick_token
        self.params = config.kick_params_to_get_token
        self.invalidated = 0

    def invalidate(self):
        self.invalidated += 1


def make_provider(handler):
    config = SimpleNamespace(
        url_kick_api="https://api.kick.com/public/v1",
        url_kick_token="https://id.kick.com/oauth/token",
        kick_params_to_get_token={"client_id": "id", "client_secret": "secret", "grant_type": "client_credentials"},
    )
    calls = []

    async def request(url, params):
        calls.append((url, params))
        return handler(url, params)

    provider = KickProvider(config, request, FakeTokens(config))
    return provider, calls


class KickProviderProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_profiles_returns_slug_and_username(self):
        def handler(url, params):
            if url.endswith("/channels"):
                return [{"broadcaster_user_id": 42, "slug": "OldSlug"}]
            if url.endswith("/users"):
                return [{"user_id": 42, "name": "NewUsername"}]
            raise AssertionError(url)

        provider, calls = make_provider(handler)
        profiles = await provider.fetch_profiles(["42"])
        self.assertEqual(profiles, [("42", "oldslug", "NewUsername")])
        self.assertEqual(calls[0][1], {"broadcaster_user_id": ["42"]})
        self.assertEqual(calls[1][1], {"id": ["42"]})

    async def test_fetch_profiles_keeps_slug_when_username_lookup_fails(self):
        def handler(url, params):
            if url.endswith("/channels"):
                return [{"broadcaster_user_id": 42, "slug": "oldslug"}]
            raise KickRequestError("Kick returned HTTP 500")

        provider, _ = make_provider(handler)
        profiles = await provider.fetch_profiles(["42"])
        self.assertEqual(profiles, [("42", "oldslug", None)])

    async def test_fetch_profiles_skips_channels_without_slug_or_id(self):
        def handler(url, params):
            if url.endswith("/channels"):
                return [{"broadcaster_user_id": 42, "slug": "valid"},
                        {"broadcaster_user_id": None, "slug": "missing_id"},
                        {"broadcaster_user_id": 43, "slug": None}]
            return [{"user_id": 42, "name": "Valid"}]

        provider, _ = make_provider(handler)
        profiles = await provider.fetch_profiles(["42", "43"])
        self.assertEqual(profiles, [("42", "valid", "Valid")])

    async def test_fetch_live_by_slug_includes_username_from_users_endpoint(self):
        def handler(url, params):
            if url.endswith("/channels"):
                return [{"broadcaster_user_id": 42, "slug": "oldslug", "stream": {"is_live": False}}]
            if url.endswith("/users"):
                return [{"user_id": 42, "name": "NewUsername"}]
            if url.endswith("/users/livestreams"):
                return []
            raise AssertionError(url)

        provider, calls = make_provider(handler)
        live_by_id, live_by_login, profiles = await provider.fetch_live(logins=("oldslug",))
        self.assertEqual((live_by_id, live_by_login), ([], []))
        self.assertEqual(profiles, [("42", "oldslug", "NewUsername")])
        self.assertTrue(any(url.endswith("/users") for url, _ in calls))


if __name__ == "__main__":
    unittest.main()
