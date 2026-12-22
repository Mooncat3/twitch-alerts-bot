import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from streamer_view import (
    MainListEntry, apply_streamer_name, current_streamer_groups, format_tracked_channels, main_list_entries,
    notification_groups, streamer_label,
)


def streamer(row_id, login, twitch_id="42", *, display=None, current=True, last_seen=None, platform="twitch"):
    return SimpleNamespace(id=row_id, platform=platform, channel_name=login, user_id=twitch_id, display_name=display,
                           login_current=current, last_seen=last_seen, previous_logins=None, previous_display_names=None)


class StreamerViewTests(unittest.TestCase):
    def test_label_prefers_display_name_and_falls_back_to_login(self):
        self.assertEqual(streamer_label(streamer("row", "the_login", display="TheDisplayName")), "TheDisplayName")
        self.assertEqual(streamer_label(streamer("row", "the_login", display="  ")), "the_login")

    def test_badge_uses_each_streamers_own_platform(self):
        self.assertTrue(streamer_label(streamer("t", "same_login", platform="twitch"), badge=True).startswith("🟣 "))
        self.assertTrue(streamer_label(streamer("k", "same_login", platform="kick"), badge=True).startswith("🟢 "))
        self.assertTrue(streamer_label(streamer("t", "t_login", platform="twitch"), badge=True).endswith(" t_login"))
        self.assertTrue(streamer_label(streamer("k", "k_login", platform="kick"), badge=True).endswith(" k_login"))

    def test_removal_groups_sort_alphabetically_case_insensitively_by_username(self):
        rows = [
            streamer("one", "zeta", "1"),
            streamer("two", "Beta", "2", platform="kick"),
            streamer("three", "alpha", "3", display="aardvark"),
            streamer("four", "ALPHA", "4", display="Zulu"),
        ]
        groups = current_streamer_groups(rows)
        self.assertEqual([group.profile.id for group in groups], ["three", "two", "one", "four"])
        self.assertEqual([streamer_label(group.profile) for group in groups],
                         ["aardvark", "Beta", "zeta", "Zulu"])

    def test_renamed_aliases_share_one_entry_with_current_profile_and_live_status(self):
        rows = [streamer("old", "old_login", current=False), streamer("new", "new_login", display="NewName")]
        streams = {"old": SimpleNamespace(online=True), "new": SimpleNamespace(online=False)}
        self.assertEqual(main_list_entries(rows, streams), [MainListEntry("new", "old", ("old_login",))])
        self.assertEqual([row.channel_name for row in rows], ["old_login", "new_login"])

    def test_duplicate_aliases_use_the_latest_last_seen_for_offline_status(self):
        rows = [streamer("old", "current_login", last_seen=datetime(2025, 1, 1)),
                streamer("new", "current_login", last_seen=datetime(2025, 1, 2))]
        streams = {row.id: SimpleNamespace(online=False) for row in rows}
        self.assertEqual(main_list_entries(rows, streams), [MainListEntry("new", "new")])

    def test_rename_keeps_old_nickname_with_old_login_and_does_not_guess_a_new_display_name(self):
        profile = streamer("saved_id", "old_login", display="OldNickname")
        apply_streamer_name(profile, "middle_login", "MiddleNickname")
        apply_streamer_name(profile, "new_login", None)

        self.assertEqual((profile.id, profile.channel_name, profile.display_name), ("saved_id", "new_login", None))
        self.assertEqual(profile.previous_logins, ["old_login", "middle_login"])
        self.assertEqual(profile.previous_display_names, {"old_login": "OldNickname", "middle_login": "MiddleNickname"})
        self.assertEqual(main_list_entries([profile], {})[0].former_names,
                         ("OldNickname (old_login)", "MiddleNickname (middle_login)"))
        self.assertEqual(streamer_label(profile), "new_login")

    def test_notification_options_are_grouped_and_only_the_selected_bit_changes(self):
        old = streamer("old", "former_login", current=False)
        new = streamer("new", "new_login", display="NewDisplay")
        older_follow = SimpleNamespace(id=1, streamer_id="old", alert_settings=0b001)
        newer_follow = SimpleNamespace(id=2, streamer_id="new", alert_settings=0b110)
        (group,) = notification_groups([(old, older_follow), (new, newer_follow)])

        self.assertEqual((group.streamer_id, group.label, group.alert_settings), ("new", "NewDisplay", 0b111))
        self.assertTrue(group.toggle(0, 3))
        self.assertEqual([older_follow.alert_settings, newer_follow.alert_settings], [0b001, 0b010])
        self.assertTrue(group.toggle(0, 3))
        self.assertEqual([older_follow.alert_settings, newer_follow.alert_settings], [0b101, 0b110])
        self.assertFalse(group.toggle(3, 3))

    def test_notification_settings_sort_by_display_name_with_login_fallback(self):
        rows = [streamer("first", "aardvark", "1", display="Zulu"),
                streamer("second", "Beta", "2"), streamer("third", "zeta", "3", display="alice")]
        groups = notification_groups([(row, SimpleNamespace(alert_settings=mask))
                                      for row, mask in zip(rows, [1, 2, 4])])
        self.assertEqual([(group.label, group.alert_settings) for group in groups],
                         [("alice", 4), ("Beta", 2), ("Zulu", 1)])

    def test_active_paths_pick_one_current_profile_and_exclude_a_former_login_lookup(self):
        old = streamer("old", "old_login", current=None)
        current = streamer("current", "new_login", display="NewName")
        current.previous_logins = ["older_login"]
        retired = streamer("legacy", "OLD_LOGIN", None)
        retired_pending = streamer("login:older", "older_login", None)
        fresh = streamer("login:fresh", "untested", None)

        groups = current_streamer_groups([old, retired, retired_pending, fresh], [current])
        self.assertEqual({group.profile.id: group.streamer_ids for group in groups}, {
            "current": ("current", "old"), "login:fresh": ("login:fresh",),
        })
        self.assertEqual(old.channel_name, "old_login")

    def test_current_profile_can_be_used_by_an_old_follow_without_a_separate_row(self):
        old = streamer("old", "old_login", current=False)
        current = streamer("current", "new_login", display="NewName")
        streams = {"current": SimpleNamespace(online=True)}
        self.assertEqual(main_list_entries([old], streams, related_profiles=[current]),
                         [MainListEntry("current", "current", ("old_login",))])
        self.assertEqual(current_streamer_groups([old]), [])

    def test_a_recycled_login_on_another_verified_account_is_not_hidden_or_merged(self):
        first = streamer("former_owner", "new_login", "1")
        first.previous_logins = ["reused"]
        second = streamer("current_owner", "reused", "2")
        unresolved = streamer("old_follow", "reused", None)
        groups = current_streamer_groups([first, second, unresolved])
        self.assertEqual({group.profile.user_id for group in groups}, {"1", "2"})

    def test_reused_login_does_not_merge_distinct_ids_or_unresolved_accounts(self):
        rows = [streamer("first", "reused", "1"), streamer("second", "reused", "2"),
                streamer("pending", "reused", None), streamer("pending_alias", "Reused", "")]
        self.assertEqual({entry.profile_id for entry in main_list_entries(rows, {})}, {"first", "second", "pending"})

    def test_tracked_channel_breakdown_shows_total_and_each_platform(self):
        self.assertEqual(format_tracked_channels({"twitch": 3, "kick": 2}),
                         "5\n\n🟣 Twitch: 3\n🟢 Kick: 2")
        self.assertEqual(format_tracked_channels({}), "0\n\n🟣 Twitch: 0\n🟢 Kick: 0")
