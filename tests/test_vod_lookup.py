import asyncio
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from platforms import KICK, TWITCH, vod_url
from vod_lookup import (
    can_search_vod, fetch_kick_videos, fetch_twitch_videos, find_kick_vod, find_twitch_vod, kick_vod_slugs,
)


def kick_entry(entry_id, uuid, *, start="2026-12-19 19:34:30", is_live=False, **video_fields):
    video = {"id": entry_id + 1000, "live_stream_id": entry_id, "uuid": uuid, "status": "public",
             "is_pruned": False, "is_private": False, "deleted_at": None}
    video.update(video_fields)
    return {"id": entry_id, "start_time": start, "is_live": is_live, "video": video}


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, loads=None):
        return loads(self._payload) if loads and not isinstance(self._payload, dict) else self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, params=None, headers=None, **kwargs):
        self.calls.append((url, params, headers))
        return self.response


class KickVodMatchingTests(unittest.TestCase):
    def test_matches_stream_id_to_video_uuid(self):
        entries = [
            kick_entry(200, "new-uuid", start="2026-12-20 10:00:00"),
            kick_entry(100, "old-uuid", start="2026-12-19 19:34:30"),
        ]
        self.assertEqual(find_kick_vod(entries, stream_id="old-uuid"), "old-uuid")
        self.assertEqual(find_kick_vod(entries, stream_id="new-uuid"), "new-uuid")

    def test_matches_numeric_livestream_id(self):
        entries = [kick_entry(145050431, "01a29b11-1248-789c-82d7-fc755a8a2b35")]
        self.assertEqual(find_kick_vod(entries, stream_id="145050431"), "01a29b11-1248-789c-82d7-fc755a8a2b35")

    def test_falls_back_to_closest_start_time_within_tolerance(self):
        entries = [
            kick_entry(1, "far", start="2026-12-19 12:00:00"),
            kick_entry(2, "near", start="2026-12-19 19:35:10"),
            kick_entry(3, "other", start="2026-12-17 22:08:46"),
        ]
        start = datetime(2026, 12, 19, 19, 34, 30)
        self.assertEqual(find_kick_vod(entries, stream_id="missing", start_time=start), "near")

    def test_ignores_live_pruned_private_and_non_public_videos(self):
        entries = [
            kick_entry(1, "live", is_live=True),
            kick_entry(2, "pruned", is_pruned=True),
            kick_entry(3, "private", is_private=True),
            kick_entry(4, "deleted", deleted_at="2026-12-20T00:00:00Z"),
            kick_entry(5, "processing", status="processing"),
            {"id": 6, "start_time": "2026-12-19 19:34:30", "is_live": False, "video": None},
        ]
        self.assertIsNone(find_kick_vod(entries, stream_id="pruned", start_time=datetime(2026, 12, 19, 19, 34, 30)))

    def test_returns_none_for_empty_or_invalid_payload(self):
        self.assertIsNone(find_kick_vod([], stream_id="any"))
        self.assertIsNone(find_kick_vod(None, stream_id="any"))
        self.assertIsNone(find_kick_vod({"error": "Not Found"}, stream_id="any"))

    def test_slugs_prefer_current_login_then_recorded_and_previous_names(self):
        self.assertEqual(kick_vod_slugs("old_slug", "new_slug", ("older_slug", "OLD_SLUG")),
                         ["new_slug", "old_slug", "older_slug"])
        self.assertEqual(kick_vod_slugs("recorded"), ["recorded"])
        self.assertEqual(kick_vod_slugs(None, "  "), [])


class VodEligibilityAndLinkTests(unittest.TestCase):
    def test_search_button_eligibility_per_platform(self):
        kick_row = SimpleNamespace(platform=KICK, user_id="42", stream_id="uuid", channel_name="slug")
        self.assertTrue(can_search_vod(KICK, kick_row, "slug"))
        self.assertTrue(can_search_vod(KICK, SimpleNamespace(platform=KICK, user_id=None, stream_id=None,
                                                              channel_name="slug"), None))
        self.assertFalse(can_search_vod(KICK, SimpleNamespace(platform=KICK, user_id="42", stream_id=None,
                                                               channel_name=None), None))
        twitch_row = SimpleNamespace(platform=TWITCH, user_id="42", stream_id="123", channel_name="login")
        self.assertTrue(can_search_vod(TWITCH, twitch_row))
        self.assertFalse(can_search_vod(TWITCH, SimpleNamespace(platform=TWITCH, user_id="42", stream_id=None,
                                                               channel_name="login")))

    def test_vod_urls_use_channel_slug_for_kick(self):
        uuid = "01a28fcc-7170-75a6-b49e-bc0c8ca3707f"
        self.assertEqual(vod_url(KICK, uuid, "xqc"), f"https://kick.com/xqc/videos/{uuid}")
        self.assertEqual(vod_url(TWITCH, "12345"), "https://twitch.tv/videos/12345")
        self.assertIsNone(vod_url(KICK, uuid))

    def test_twitch_vod_lookup_matches_stream_id(self):
        records = [{"id": "111", "stream_id": "other"}, {"id": "222", "stream_id": "target"}]
        self.assertEqual(find_twitch_vod(records, "target"), "222")
        self.assertIsNone(find_twitch_vod(records, "missing"))
        self.assertIsNone(find_twitch_vod(None, "target"))


class KickVodFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_channel_videos_with_slug_in_path(self):
        entries = [kick_entry(1, "uuid")]
        session = FakeSession(FakeResponse(200, entries))
        result = await fetch_kick_videos(session, "https://kick.com/api/v2/channels/{slug}/videos", "Streamer_One")
        self.assertEqual(result, entries)
        self.assertEqual(session.calls[0][0], "https://kick.com/api/v2/channels/Streamer_One/videos")
        self.assertEqual(session.calls[0][2], {"Accept": "application/json"})

    async def test_non_200_and_unexpected_payload_return_none(self):
        session = FakeSession(FakeResponse(404, {"error": "Not Found"}))
        self.assertIsNone(await fetch_kick_videos(session, "https://kick.com/{slug}", "missing"))
        session = FakeSession(FakeResponse(200, {"error": "Not Found"}))
        self.assertIsNone(await fetch_kick_videos(session, "https://kick.com/{slug}", "missing"))

    async def test_twitch_fetch_uses_archive_filter(self):
        session = FakeSession(FakeResponse(200, {"data": [{"id": "1", "stream_id": "2"}]}))
        result = await fetch_twitch_videos(session, "https://api.twitch.tv/helix/videos", "42")
        self.assertEqual(result, [{"id": "1", "stream_id": "2"}])
        self.assertEqual(session.calls[0][1], {"type": "archive", "user_id": "42"})
        self.assertIsNone(await fetch_twitch_videos(FakeSession(FakeResponse(500, {})),
                                                    "https://api.twitch.tv/helix/videos", "42"))


if __name__ == "__main__":
    unittest.main()
