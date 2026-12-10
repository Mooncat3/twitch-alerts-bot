import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from twitch_helix import fetch_live_streams, fetch_users_by_id, resolve_user_logins


class HelixTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_streams_use_id_filters_in_batches(self):
        request = AsyncMock(side_effect=[[{"user_id": "1"}], [{"user_id": "101"}]])
        ids = [str(n) for n in range(1, 102)]
        records = await fetch_live_streams(request, "streams", ids + ["1"])

        self.assertEqual(request.await_args_list, [
            call("streams", {"user_id": ids[:100], "first": 100, "type": "live"}),
            call("streams", {"user_id": ids[100:], "first": 1, "type": "live"}),
        ])
        self.assertEqual([record["user_id"] for record in records], ["1", "101"])

    async def test_user_lookup_uses_id_except_when_resolving_logins(self):
        request = AsyncMock(return_value=[])
        await fetch_users_by_id(request, "users", ["42"])
        await resolve_user_logins(request, "users", ["new_subscription"])
        await fetch_live_streams(request, "streams", [])

        self.assertEqual(request.await_args_list, [
            call("users", {"id": ["42"]}),
            call("users", {"login": ["new_subscription"]}),
        ])
