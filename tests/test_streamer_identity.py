import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from models import Database, PastBroadcast, Streamer, User, UserFollowing
from streamer_identity import (
    find_streamer_for_login, followed_streamers, history_groups_for_user, learn_live_streamer_ids,
    new_streamer_for_login, sync_streamer_profiles,
)


class StreamerIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(db_path=Path(directory.name) / "bot.db")
        self.addCleanup(self.db.engine.dispose)

    def test_rename_keeps_subscriptions_and_all_history_linked_by_id(self):
        seen = datetime(2025, 1, 2)
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="original", channel_name="second_login", display_name="SecondName", user_id="42", last_seen=seen),
                User(id="chat", reg_date=datetime(2025, 1, 1)),
                UserFollowing(user_id="chat", streamer_id="original", alert_settings=5),
                PastBroadcast(id=1, channel_name="first_login", user_id="42"),
                PastBroadcast(id=2, channel_name="second_login", user_id="42"),
                PastBroadcast(id=3, channel_name="first_login", user_id="99"),
            ])
            session.commit()

            sync_streamer_profiles(session, [("42", "current_login", "Current_Login")])
            session.commit()

            (streamer,) = followed_streamers(session)
            self.assertEqual((streamer.id, streamer.user_id, streamer.channel_name, streamer.display_name),
                             ("original", "42", "current_login", "Current_Login"))
            self.assertEqual((streamer.previous_logins, streamer.last_seen), (["second_login"], seen))
            self.assertEqual(streamer.previous_display_names, {"second_login": "SecondName"})
            self.assertEqual(session.query(UserFollowing).one().alert_settings, 5)
            self.assertEqual({group.label: group.broadcast_ids for group in history_groups_for_user(session, "chat")},
                             {"first_login": (1,), "SecondName (second_login)": (2,)})
            self.assertEqual(history_groups_for_user(session, "other_chat"), [])
            self.assertEqual(session.get(PastBroadcast, 3).channel_name, "first_login")

    def test_pending_login_learns_from_matching_live_response_and_keeps_all_aliases(self):
        seen = datetime(2025, 1, 2)
        with self.db.get_session() as session:
            pending = new_streamer_for_login("new_login")
            session.add_all([pending, Streamer(id="old", channel_name="old_login", user_id="42", last_seen=seen)])
            session.commit()

            self.assertIsNone(pending.user_id)
            self.assertEqual(find_streamer_for_login(session, "New_Login").id, pending.id)
            learn_live_streamer_ids(session, [(pending.id, "99", "wrong_login")])
            self.assertIsNone(pending.user_id)
            learn_live_streamer_ids(session, [(pending.id, "42", "new_login")])
            sync_streamer_profiles(session, [("42", "new_login", "New_Login")])
            session.commit()

            self.assertEqual(pending.user_id, "42")
            old = session.get(Streamer, "old")
            self.assertEqual((old.channel_name, old.previous_logins, old.last_seen), ("new_login", ["old_login"], seen))
            self.assertEqual(session.query(Streamer).count(), 2)

    def test_empty_lookup_leaves_known_login_and_last_seen_untouched(self):
        seen = datetime(2025, 1, 2)
        with self.db.get_session() as session:
            streamer = Streamer(id="missing", channel_name="old_login", display_name="Old_Login",
                                user_id="42", last_seen=seen)
            session.add(streamer)
            session.commit()
            sync_streamer_profiles(session, [])
            session.commit()
            self.assertEqual((streamer.channel_name, streamer.display_name, streamer.last_seen),
                             ("old_login", "Old_Login", seen))

    def test_recycled_login_never_erases_former_owners_name_or_id(self):
        with self.db.get_session() as session:
            former = Streamer(id="former", channel_name="reused", user_id="42")
            current = Streamer(id="current", channel_name="another_login", user_id="99")
            session.add_all([former, current])
            session.commit()
            sync_streamer_profiles(session, [("99", "reused", "Reused")])
            session.commit()
            self.assertEqual((former.channel_name, former.user_id, former.login_current), ("reused", "42", False))
            self.assertEqual(find_streamer_for_login(session, "reused").id, current.id)
