import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from twitch_helix import fetch_live_streams, fetch_live_streams_by_login, fetch_users_by_id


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

    async def test_unknown_ids_use_login_filters_on_streams_not_users(self):
        request = AsyncMock(return_value=[])
        logins = [f"channel_{n}" for n in range(101)]
        await fetch_live_streams_by_login(request, "streams", logins + [logins[0]])
        await fetch_live_streams(request, "streams", [])
        await fetch_live_streams_by_login(request, "streams", [])
        await fetch_users_by_id(request, "users", ["42"])

        self.assertEqual(request.await_args_list, [
            call("streams", {"user_login": logins[:100], "first": 100, "type": "live"}),
            call("streams", {"user_login": logins[100:], "first": 1, "type": "live"}),
            call("users", {"id": ["42"]}),
        ])
