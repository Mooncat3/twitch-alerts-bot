import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from models import Database, PastBroadcast, Streamer, User, UserFollowing
from streamer_identity import (
    broadcast_history, followed_streamers, legacy_login_candidates, register_resolved_streamer, sync_streamer_profiles,
)


class StreamerIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(db_path=Path(directory.name) / "bot.db")
        self.addCleanup(self.db.engine.dispose)

    def test_rename_keeps_subscriptions_and_all_history_linked_by_id(self):
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="original", channel_name="second_login", user_id="42"),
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
            self.assertEqual(session.query(UserFollowing).one().alert_settings, 5)
            self.assertEqual([row.channel_name for row in broadcast_history(session, "original").order_by(PastBroadcast.id)],
                             ["first_login", "second_login"])
            self.assertEqual(session.get(PastBroadcast, 3).channel_name, "first_login")

    def test_new_subscription_never_reuses_another_accounts_identity(self):
        with self.db.get_session() as session:
            session.add(Streamer(id="former_owner", channel_name="reused", user_id="42"))
            session.commit()

            new = register_resolved_streamer(session, {"id": "99", "login": "reused", "display_name": "Reused"})
            session.commit()

            self.assertNotEqual(new.id, "former_owner")
            self.assertEqual((new.user_id, new.channel_name), ("99", "reused"))
            former_owner = session.get(Streamer, "former_owner")
            self.assertEqual(former_owner.user_id, "42")
            self.assertIsNone(former_owner.channel_name)
            self.assertEqual(former_owner.display_name, "reused")

    def test_does_not_reassign_legacy_follows_with_conflicting_history(self):
        with self.db.get_session() as session:
            session.add_all([
                Streamer(id="Reused", channel_name="Reused"),
                UserFollowing(user_id="chat", streamer_id="Reused"),
                PastBroadcast(channel_name="reused", user_id="42"),
                PastBroadcast(channel_name="reused", user_id="99"),
            ])
            session.commit()

            self.assertEqual(legacy_login_candidates(session).all(), [])
            registered = register_resolved_streamer(session, {"id": "99", "login": "reused", "display_name": "Reused"})
            session.commit()

            self.assertNotEqual(registered.id, "Reused")
            self.assertIsNone(session.get(Streamer, "Reused").user_id)
            self.assertEqual(session.query(UserFollowing).one().streamer_id, "Reused")

    def test_legacy_login_resolution_matches_case_insensitively(self):
        with self.db.get_session() as session:
            session.add(Streamer(id="Old_Name", channel_name="Old_Name"))
            session.commit()
            streamer = register_resolved_streamer(session, {"id": "42", "login": "old_name", "display_name": "Old_Name"})
            session.commit()

            self.assertEqual((streamer.id, streamer.channel_name, streamer.user_id), ("Old_Name", "old_name", "42"))
            self.assertEqual(session.query(Streamer).count(), 1)

    def test_a_missing_profile_keeps_the_last_display_name_but_not_the_link(self):
        with self.db.get_session() as session:
            session.add(Streamer(id="gone", channel_name="old_login", display_name="Old_Login", user_id="42"))
            session.commit()
            sync_streamer_profiles(session, [], checked_ids=["42"])
            session.commit()

            streamer = session.get(Streamer, "gone")
            self.assertIsNone(streamer.channel_name)
            self.assertEqual((streamer.display_name, streamer.user_id), ("Old_Login", "42"))
