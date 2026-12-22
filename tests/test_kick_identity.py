import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from models import Database, PastBroadcast, Streamer, User, UserFollowing
from platforms import KICK, TWITCH
from streamer_identity import (
    find_streamer_for_login, followed_streamers, history_groups_for_user, learn_live_streamer_ids,
    new_streamer_for_login, notification_groups_for_user, sync_streamer_profiles, tracked_streamer_counts,
    unfollow_streamer,
)
from streamer_view import current_streamer_groups, main_list_entries


class KickIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(db_path=Path(directory.name) / "bot.db")
        self.addCleanup(self.db.engine.dispose)

    def test_same_username_on_twitch_and_kick_are_distinct_streamers(self):
        with self.db.get_session() as session:
            session.add(User(id="chat", reg_date=datetime(2025, 1, 1)))
            twitch = find_streamer_for_login(session, "shared") or new_streamer_for_login("shared", TWITCH)
            kick = find_streamer_for_login(session, "shared", KICK) or new_streamer_for_login("shared", KICK)
            session.add_all([twitch, kick])
            session.add_all([UserFollowing(user_id="chat", streamer_id=twitch.id),
                             UserFollowing(user_id="chat", streamer_id=kick.id)])
            session.commit()

            self.assertNotEqual(twitch.id, kick.id)
            self.assertEqual((twitch.platform, kick.platform), ("twitch", "kick"))
            self.assertEqual(session.query(UserFollowing).count(), 2)
            # Re-adding keeps resolving to the platform-specific row.
            self.assertEqual(find_streamer_for_login(session, "SHARED").id, twitch.id)
            self.assertEqual(find_streamer_for_login(session, "SHARED", KICK).id, kick.id)
            self.assertIsNone(find_streamer_for_login(session, "missing", KICK))

    def test_kick_rename_keeps_subscriptions_and_history_by_user_id(self):
        seen = datetime(2025, 1, 2)
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="kick-1", platform=KICK, channel_name="old_slug", display_name="OldName", user_id="77", last_seen=seen),
                User(id="chat", reg_date=datetime(2025, 1, 1)),
                UserFollowing(user_id="chat", streamer_id="kick-1", alert_settings=3),
                PastBroadcast(id=1, platform=KICK, channel_name="old_slug", user_id="77", account_history=True),
            ])
            session.commit()

            sync_streamer_profiles(session, [("77", "new_slug", "NewName")], platform=KICK)
            session.commit()

            (streamer,) = followed_streamers(session)
            self.assertEqual((streamer.id, streamer.channel_name, streamer.display_name, streamer.platform),
                             ("kick-1", "new_slug", "NewName", "kick"))
            self.assertEqual((streamer.previous_logins, streamer.last_seen), (["old_slug"], seen))
            self.assertEqual(session.query(UserFollowing).one().alert_settings, 3)
            self.assertEqual(session.get(PastBroadcast, 1).channel_name, "old_slug")
            (group,) = history_groups_for_user(session, "chat")
            self.assertEqual((group.platform, group.label, group.broadcast_ids), ("kick", "NewName", (1,)))

    def test_kick_and_twitch_profiles_with_same_numeric_id_do_not_collide(self):
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="t", platform=TWITCH, channel_name="twitch_login", user_id="42"),
                Streamer(id="k", platform=KICK, channel_name="kick_slug", user_id="42"),
                User(id="chat", reg_date=datetime(2025, 1, 1)),
                UserFollowing(user_id="chat", streamer_id="t"),
                UserFollowing(user_id="chat", streamer_id="k"),
                PastBroadcast(id=1, platform=TWITCH, channel_name="twitch_login", user_id="42", account_history=True),
                PastBroadcast(id=2, platform=KICK, channel_name="kick_slug", user_id="42", account_history=True),
            ])
            session.commit()

            self.assertEqual(len(current_streamer_groups(followed_streamers(session, "chat"))), 2)
            self.assertEqual({group.streamer_id for group in notification_groups_for_user(session, "chat")}, {"t", "k"})
            groups = {group.platform: group for group in history_groups_for_user(session, "chat")}
            self.assertEqual((groups["twitch"].broadcast_ids, groups["kick"].broadcast_ids), ((1,), (2,)))
            self.assertEqual(sorted(groups), ["kick", "twitch"])

            # A Kick rename sync must never touch the Twitch row sharing the numeric ID.
            sync_streamer_profiles(session, [("42", "renamed_kick", "Renamed")], platform=KICK)
            session.commit()
            self.assertEqual(session.get(Streamer, "t").channel_name, "twitch_login")
            self.assertEqual(session.get(Streamer, "k").channel_name, "renamed_kick")

    def test_pending_kick_subscription_learns_id_without_touching_history_names(self):
        with self.db.get_session() as session:
            pending = new_streamer_for_login("new_slug", KICK)
            session.add(pending)
            session.commit()
            learn_live_streamer_ids(session, [(pending.id, "99", "new_slug")])
            session.commit()
            self.assertEqual((pending.user_id, pending.platform), ("99", "kick"))

    def test_unfollow_respects_platform_for_same_username_and_same_numeric_id(self):
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="t", platform=TWITCH, channel_name="shared", user_id="42"),
                Streamer(id="k", platform=KICK, channel_name="shared", user_id="42"),
                Streamer(id="other", platform=TWITCH, channel_name="someone", user_id="9"),
                User(id="chat", reg_date=datetime(2025, 1, 1)),
                UserFollowing(user_id="chat", streamer_id="t"),
                UserFollowing(user_id="chat", streamer_id="k"),
                UserFollowing(user_id="chat", streamer_id="other"),
            ])
            session.commit()

            # Wrong platform for the chosen id must not remove either follow.
            self.assertFalse(unfollow_streamer(session, "chat", "k", TWITCH))
            self.assertEqual({f.streamer_id for f in session.query(UserFollowing).filter_by(user_id="chat")}, {"t", "k", "other"})

            self.assertTrue(unfollow_streamer(session, "chat", "k", KICK))
            self.assertEqual({f.streamer_id for f in session.query(UserFollowing).filter_by(user_id="chat")}, {"t", "other"})

            # Legacy callbacks without a platform still remove the selected account only.
            self.assertTrue(unfollow_streamer(session, "chat", "t"))
            self.assertEqual({f.streamer_id for f in session.query(UserFollowing).filter_by(user_id="chat")}, {"other"})

    def test_main_list_entries_carry_platform_for_badges(self):
        rows = [SimpleNamespace(id="t", channel_name="a", user_id="1", display_name=None, platform=TWITCH,
                                login_current=True, last_seen=None, previous_logins=None, previous_display_names=None),
                SimpleNamespace(id="k", channel_name="a", user_id="1", display_name=None, platform=KICK,
                                login_current=True, last_seen=None, previous_logins=None, previous_display_names=None)]
        self.assertEqual({(entry.platform, entry.profile_id) for entry in main_list_entries(rows, {})},
                         {("twitch", "t"), ("kick", "k")})

    def test_tracked_streamer_counts_only_current_accounts_split_by_platform(self):
        with self.db.get_session() as session:
            session.add_all([
                # One Twitch account followed through an old and a new login row, plus a retired alias.
                Streamer(id="twitch-current", platform=TWITCH, channel_name="new_login", user_id="42", login_current=True),
                Streamer(id="twitch-alias", platform=TWITCH, channel_name="old_login", user_id="42", login_current=False),
                Streamer(id="twitch-retired", platform=TWITCH, channel_name="gone", user_id="7", login_current=False),
                Streamer(id="twitch-other", platform=TWITCH, channel_name="other", user_id="8"),
                # Kick account with the same login and numeric ID stays distinct and counts separately.
                Streamer(id="kick-shared", platform=KICK, channel_name="new_login", user_id="42", login_current=True),
                Streamer(id="kick-other", platform=KICK, channel_name="dropped", user_id="99"),
                User(id="chat", reg_date=datetime(2025, 1, 1)),
                User(id="other_chat", reg_date=datetime(2025, 1, 1)),
                UserFollowing(user_id="chat", streamer_id="twitch-current"),
                UserFollowing(user_id="chat", streamer_id="twitch-alias"),
                UserFollowing(user_id="chat", streamer_id="twitch-retired"),
                UserFollowing(user_id="chat", streamer_id="kick-shared"),
                UserFollowing(user_id="other_chat", streamer_id="twitch-other"),
                UserFollowing(user_id="other_chat", streamer_id="kick-other"),
            ])
            session.commit()
            self.assertEqual(tracked_streamer_counts(session), {TWITCH: 2, KICK: 2})
            self.assertEqual(tracked_streamer_counts(session, "chat"), {TWITCH: 1, KICK: 1})
            self.assertEqual(tracked_streamer_counts(session, "nobody"), {TWITCH: 0, KICK: 0})


class KickMigrationTests(unittest.TestCase):
    def test_existing_records_default_to_twitch_and_kick_rows_coexist(self):
        import sqlite3
        from streamer_schema import migrate_streamer_schema

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE streamers (channel_name VARCHAR PRIMARY KEY, display_name VARCHAR, last_seen DATETIME);
            CREATE TABLE user_following (id INTEGER PRIMARY KEY, user_id VARCHAR, channel_name VARCHAR, alert_settings INTEGER);
            CREATE TABLE temp_stream_info (id INTEGER PRIMARY KEY, channel_name VARCHAR, category_history JSON);
            CREATE TABLE past_broadcasts (id INTEGER PRIMARY KEY, channel_name VARCHAR, start_time DATETIME,
                end_time DATETIME, is_full BOOLEAN, stream_id VARCHAR, user_id VARCHAR, avg_viewers INTEGER,
                max_viewers INTEGER, vod_id VARCHAR, title_history JSON, category_history JSON);
            INSERT INTO streamers VALUES ('legacy', 'Legacy', '2025-02-01');
            INSERT INTO past_broadcasts (id, channel_name, user_id, start_time) VALUES (1, 'legacy', '42', '2025-01-01');
            INSERT INTO temp_stream_info (id, channel_name) VALUES (1, 'legacy');
        """)
        with db:
            migrate_streamer_schema(db.execute)
        self.assertEqual(db.execute("SELECT platform, last_seen FROM streamers WHERE id = 'legacy'").fetchone(),
                         ("twitch", "2025-02-01"))
        self.assertEqual(db.execute("SELECT platform, user_id FROM past_broadcasts WHERE id = 1").fetchone(),
                         ("twitch", "42"))
        self.assertEqual(db.execute("SELECT platform FROM temp_stream_info WHERE id = 1").fetchone(), ("twitch",))

        with db:
            db.execute("INSERT INTO streamers (id, platform, channel_name, user_id) VALUES ('kick:42', 'kick', 'legacy', '42')")
            db.execute("INSERT INTO past_broadcasts (platform, channel_name, user_id, account_history) VALUES ('kick', 'legacy', '42', 1)")
        with db:
            migrate_streamer_schema(db.execute)
        with db:
            migrate_streamer_schema(db.execute)
        self.assertEqual(db.execute("SELECT id, platform FROM streamers ORDER BY id").fetchall(),
                         [("kick:42", "kick"), ("legacy", "twitch")])
        self.assertEqual(db.execute("SELECT platform, channel_name, account_history FROM past_broadcasts ORDER BY id").fetchall(),
                         [("twitch", "legacy", None), ("kick", "legacy", 1)])


if __name__ == "__main__":
    unittest.main()
