import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from broadcast_history import group_broadcasts


def streamer(local_id, login, twitch_id="42", current=True):
    return SimpleNamespace(id=local_id, channel_name=login, user_id=twitch_id, display_name=login, login_current=current)


def broadcast(row_id, login, stream_id, twitch_id="42", new=False, display_name=None):
    return SimpleNamespace(id=row_id, channel_name=login, user_id=twitch_id, stream_id=stream_id,
                           account_history=new, display_name=display_name)


class BroadcastHistoryTests(unittest.TestCase):
    def test_alias_subscriptions_share_new_history_but_keep_recorded_legacy_logins_separate(self):
        streamers = [streamer("old_follow", "latest_login"), streamer("new_follow", "latest_login")]
        records = [
            broadcast(1, "old_login", "1"),
            broadcast(2, "latest_login", "2"),
            broadcast(3, "old_login", "3", new=True),
            broadcast(4, "latest_login", "4", new=True),
            broadcast(5, "OLD_LOGIN", "1"),
        ]
        self.assertEqual({group.label: group.broadcast_ids for group in group_broadcasts(streamers, records)}, {
            "old_login": (1,), "latest_login": (2, 3, 4),
        })

    def test_later_rename_keeps_the_new_account_group_and_its_key(self):
        streamers = [streamer("same_follow", "another_login")]
        records = [broadcast(1, "old_login", "1"), broadcast(2, "middle_login", "2", new=True),
                   broadcast(3, "middle_login", "2", new=True), broadcast(4, "another_login", "3", new=True)]
        groups = {group.key: (group.label, group.broadcast_ids) for group in group_broadcasts(streamers, records)}
        self.assertEqual(groups, {"h:1": ("old_login", (1,)), "a:42": ("another_login", (2, 4))})

    def test_current_channel_picker_uses_display_name_and_legacy_group_keeps_recorded_login(self):
        account = streamer("follow", "current_login")
        account.display_name = "CurrentDisplayName"
        records = [broadcast(1, "historic_login", "1"), broadcast(2, "current_login", "2", new=True)]
        self.assertEqual({group.key: group.label for group in group_broadcasts([account], records)}, {
            "a:42": "CurrentDisplayName", "h:1": "historic_login",
        })
        account.display_name = None
        self.assertEqual({group.key: group.label for group in group_broadcasts([account], records)}, {
            "a:42": "current_login", "h:1": "historic_login",
        })

    def test_legacy_labels_use_the_recorded_name_or_a_matching_alias_not_the_current_name(self):
        account = streamer("follow", "current_login")
        account.display_name = "CurrentNickname"
        former = streamer("alias", "old_login")
        former.display_name = "OldNickname"
        records = [broadcast(1, "old_login", "1"), broadcast(2, "missing_login", "2"),
                   broadcast(3, "older_login", "3", display_name="RecordedNickname")]
        groups = {g.key: g for g in group_broadcasts([account], records, related_profiles=[former])}
        self.assertEqual([groups[f"h:{i}"].label_for_broadcast(record) for i, record in enumerate(records, 1)],
                         ["OldNickname", "missing_login", "RecordedNickname"])
        self.assertEqual(groups["h:1"].label, "OldNickname (old_login)")
        self.assertEqual(groups["h:3"].label, "RecordedNickname (older_login)")

    def test_legacy_aliases_stay_separate_even_if_broadcast_ids_match(self):
        streamers = [streamer("same_follow", "current_login")]
        records = [broadcast(1, "old_login", "1"), broadcast(2, "earlier_login", "1")]
        groups = {group.key: (group.label, group.broadcast_ids) for group in group_broadcasts(streamers, records)}
        self.assertEqual(groups, {"h:1": ("old_login", (1,)), "h:2": ("earlier_login", (2,))})

    def test_login_reuse_does_not_attach_an_unfollowed_accounts_history(self):
        streamers = [streamer("new_owner", "reused", twitch_id="77")]
        records = [broadcast(1, "reused", "1"), broadcast(2, "reused", None, twitch_id="77"),
                   broadcast(3, "reused", None, twitch_id="77")]
        groups = group_broadcasts(streamers, records)
        self.assertEqual([(group.key, group.broadcast_ids) for group in groups], [("a:77", (2, 3))])
