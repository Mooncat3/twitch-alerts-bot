import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from streamer_schema import migrate_streamer_schema


class StreamerMigrationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE streamers (channel_name VARCHAR PRIMARY KEY, display_name VARCHAR, last_seen DATETIME);
            CREATE TABLE user_following (id INTEGER PRIMARY KEY, user_id VARCHAR,
                                         channel_name VARCHAR, alert_settings INTEGER);
            CREATE TABLE temp_stream_info (id INTEGER PRIMARY KEY,
                                           channel_name VARCHAR REFERENCES streamers(channel_name), category_history JSON);
            CREATE TABLE past_broadcasts (
                id INTEGER PRIMARY KEY, channel_name VARCHAR REFERENCES streamers(channel_name),
                start_time DATETIME, end_time DATETIME, is_full BOOLEAN, stream_id VARCHAR, user_id VARCHAR,
                avg_viewers INTEGER, max_viewers INTEGER, vod_id VARCHAR, title_history JSON, category_history JSON
            );
        """)

    def query(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def migrate(self):
        with self.db:
            migrate_streamer_schema(self.db.execute)

    def test_backfills_aliases_without_changing_names_timestamps_subscriptions_or_broadcasts(self):
        self.db.executescript("""
            INSERT INTO streamers VALUES ('old_name', 'OldName', '2025-02-01'),
                                         ('later_name', 'LaterName', '2025-01-01');
            INSERT INTO user_following VALUES (1, 'chat1', 'old_name', 2), (2, 'chat2', 'old_name', 4),
                                              (3, 'chat1', 'later_name', 1), (4, 'chat3', 'never_seen', 2);
            INSERT INTO temp_stream_info VALUES (1, 'old_name', '[{"A": 123}]');
            INSERT INTO past_broadcasts (id, channel_name, start_time, user_id, vod_id, title_history) VALUES
                (1, 'old_name', '2025-01-01', '42', 'vod1', '["Title 1"]'),
                (2, 'later_name', '2025-02-01', '42', 'vod2', '["Title 2"]'),
                (3, 'old_name', '2025-01-02', NULL, NULL, NULL);
            CREATE INDEX custom_stream_index ON past_broadcasts (stream_id);
        """)
        original_history = self.query("SELECT * FROM past_broadcasts ORDER BY id")

        self.migrate()

        self.assertEqual(self.query("SELECT id, channel_name, display_name, user_id, last_seen FROM streamers ORDER BY id"), [
            ("later_name", "later_name", "LaterName", "42", "2025-01-01"),
            ("never_seen", "never_seen", None, None, None),
            ("old_name", "old_name", "OldName", "42", "2025-02-01"),
        ])
        self.assertEqual(self.query("SELECT user_id, streamer_id, alert_settings FROM user_following ORDER BY id"), [
            ("chat1", "old_name", 2), ("chat2", "old_name", 4), ("chat1", "later_name", 1), ("chat3", "never_seen", 2),
        ])
        self.assertEqual(self.query("SELECT streamer_id, category_history FROM temp_stream_info"), [
            ("old_name", '[{"A": 123}]'),
        ])
        self.assertIn("custom_stream_index", [row[1] for row in self.query("PRAGMA index_list(past_broadcasts)")])

        with self.db:
            self.db.execute("UPDATE streamers SET channel_name = 'new_name' WHERE user_id = '42'")
            self.db.execute("INSERT INTO streamers (id, channel_name, user_id) VALUES ('twitch:99', 'old_name', '99')")
        self.migrate()

        self.assertEqual(self.query("SELECT * FROM past_broadcasts ORDER BY id"), [(*row, None, None, "twitch") for row in original_history])
        self.assertEqual(self.query("SELECT channel_name FROM past_broadcasts WHERE user_id = '42' ORDER BY id"), [
            ("old_name",), ("later_name",),
        ])
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("SELECT channel_name FROM streamers WHERE id = 'later_name'"), [("new_name",)])

    def test_reused_legacy_login_is_not_backfilled_from_ambiguous_history(self):
        self.db.executescript("""
            INSERT INTO streamers (channel_name) VALUES ('reused'), ('Reused');
            INSERT INTO past_broadcasts (channel_name, user_id) VALUES ('reused', '123'), ('Reused', '456');
        """)
        self.migrate()
        self.assertEqual(self.query("SELECT user_id FROM streamers"), [(None,), (None,)])
        self.assertEqual(self.query("SELECT user_id FROM past_broadcasts ORDER BY id"), [("123",), ("456",)])

    def test_index_upgrade_preserves_rows_and_does_not_backfill_new_subscriptions(self):
        self.migrate()
        self.db.executescript("""
            DROP INDEX ix_streamers_user_id;
            CREATE UNIQUE INDEX ix_streamers_user_id ON streamers (user_id);
            INSERT INTO streamers (id, channel_name, user_id, last_seen) VALUES
                ('known', 'known_name', '42', '2025-02-01'),
                ('old', 'old_name', NULL, '2025-01-01'),
                ('login:pending', 'old_name', '', NULL),
                ('unfollowed', 'unfollowed', NULL, '2025-01-02');
            INSERT INTO past_broadcasts (channel_name, user_id) VALUES ('old_name', '42');
        """)
        original_history = self.query("SELECT * FROM past_broadcasts")
        self.migrate()
        self.migrate()

        self.assertEqual(self.query("SELECT id, channel_name, user_id, last_seen FROM streamers ORDER BY id"), [
            ("known", "known_name", "42", "2025-02-01"), ("login:pending", "old_name", "", None),
            ("old", "old_name", "42", "2025-01-01"), ("unfollowed", "unfollowed", None, "2025-01-02"),
        ])
        self.assertEqual(self.query("SELECT * FROM past_broadcasts"), original_history)

    def test_migration_recovers_old_logins_and_only_their_recorded_display_names(self):
        self.db.executescript("""
            ALTER TABLE past_broadcasts ADD COLUMN display_name VARCHAR;
            INSERT INTO streamers VALUES ('old_login', 'OldProfile', '2025-02-01');
            INSERT INTO past_broadcasts (channel_name, user_id, display_name) VALUES ('old_login', '42', 'OldBroadcastName');
        """)
        self.migrate()
        with self.db:
            self.db.execute("UPDATE streamers SET channel_name = 'new_login', display_name = 'CurrentName'")
            self.db.execute("INSERT INTO past_broadcasts (channel_name, user_id) VALUES ('earlier_login', '42')")
        old_rows = self.query("SELECT * FROM past_broadcasts ORDER BY id")
        self.migrate()
        self.migrate()

        (current, display, seen, logins, names), = self.query(
            "SELECT channel_name, display_name, last_seen, previous_logins, previous_display_names FROM streamers"
        )
        self.assertEqual((current, display, seen), ("new_login", "CurrentName", "2025-02-01"))
        self.assertEqual(json.loads(logins), ["old_login", "earlier_login"])
        self.assertEqual(json.loads(names), {"old_login": "OldBroadcastName"})
        self.assertEqual(self.query("SELECT * FROM past_broadcasts ORDER BY id"), old_rows)

    def test_tracking_snapshots_cannot_be_deleted_or_recycled(self):
        self.db.executescript("""
            INSERT INTO streamers (channel_name) VALUES ('old_name');
            INSERT INTO temp_stream_info VALUES (1, 'old_name', '[{"Original": 123}]');
        """)
        self.migrate()
        self.migrate()
        with self.db:
            self.db.execute("UPDATE temp_stream_info SET stream_id = 'first' WHERE id = 1")
            self.db.execute("""
                INSERT INTO temp_stream_info (streamer_id, stream_id, category_history)
                VALUES ('old_name', 'second', '[{"New": 456}]')
            """)
        original = self.query("SELECT * FROM temp_stream_info ORDER BY id")
        for sql in ("DELETE FROM temp_stream_info WHERE id = 1", "DELETE FROM temp_stream_info",
                    "UPDATE temp_stream_info SET stream_id = NULL WHERE id = 1",
                    "UPDATE temp_stream_info SET stream_id = 'second' WHERE id = 1"):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.IntegrityError):
                    with self.db:
                        self.db.execute(sql)
                self.assertEqual(self.query("SELECT * FROM temp_stream_info ORDER BY id"), original)

        with self.db:
            self.db.execute("UPDATE temp_stream_info SET category_history = ? WHERE stream_id = 'second'",
                            ('[{"New": 456}, {"Later": 789}]',))
        self.assertEqual(self.query("SELECT * FROM temp_stream_info WHERE id = 1"), original[:1])

    def test_failed_upgrade_rolls_back_schema_changes(self):
        self.db.executescript("""
            INSERT INTO streamers (channel_name) VALUES ('old');
            INSERT INTO past_broadcasts (channel_name, user_id) VALUES ('old', '42');
        """)
        original_history = self.query("SELECT * FROM past_broadcasts")

        def fail_after_table_alterations(sql, args=()):
            if sql.startswith("CREATE INDEX IF NOT EXISTS ix_streamers_user_id"):
                raise sqlite3.OperationalError("simulated index failure")
            return self.db.execute(sql, args)

        with self.assertRaises(sqlite3.OperationalError):
            with self.db:
                migrate_streamer_schema(fail_after_table_alterations)

        self.assertEqual(self.query("SELECT channel_name FROM streamers"), [("old",)])
        self.assertEqual(self.query("SELECT * FROM past_broadcasts"), original_history)
        self.assertEqual(self.query("PRAGMA foreign_key_list(past_broadcasts)")[0][4], "channel_name")

    def test_unexpected_history_schema_leaves_original_tables_intact(self):
        self.db.execute("ALTER TABLE past_broadcasts ADD COLUMN custom_metadata TEXT")
        with self.assertRaisesRegex(RuntimeError, "Unexpected past_broadcasts schema"):
            self.migrate()
        self.assertIn("channel_name", [row[1] for row in self.query("PRAGMA table_info(user_following)")])
        self.assertIn("custom_metadata", [row[1] for row in self.query("PRAGMA table_info(past_broadcasts)")])
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE name = 'past_broadcasts_new'"), [])
