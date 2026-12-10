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

    def test_backfills_known_ids_and_keeps_original_broadcast_names(self):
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

        self.assertEqual(self.query("SELECT id, channel_name, user_id, last_seen FROM streamers ORDER BY id"), [
            ("later_name", "later_name", "42", "2025-02-01"), ("never_seen", "never_seen", None, None),
        ])
        self.assertEqual(self.query("SELECT user_id, streamer_id, alert_settings FROM user_following ORDER BY user_id"), [
            ("chat1", "later_name", 3), ("chat2", "later_name", 4), ("chat3", "never_seen", 2),
        ])
        self.assertEqual(self.query("SELECT streamer_id, category_history FROM temp_stream_info"), [
            ("later_name", '[{"A": 123}]'),
        ])
        self.assertIn("custom_stream_index", [row[1] for row in self.query("PRAGMA index_list(past_broadcasts)")])

        with self.db:
            self.db.execute("UPDATE streamers SET channel_name = 'new_name' WHERE user_id = '42'")
            self.db.execute("INSERT INTO streamers (id, channel_name, user_id) VALUES ('twitch:99', 'old_name', '99')")
        self.migrate()

        self.assertEqual(self.query("SELECT * FROM past_broadcasts ORDER BY id"), original_history)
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

    def test_failed_upgrade_rolls_back_schema_changes(self):
        self.db.executescript("""
            ALTER TABLE streamers ADD COLUMN user_id VARCHAR;
            INSERT INTO streamers (channel_name, user_id) VALUES ('old', '42'), ('new', '42');
            INSERT INTO past_broadcasts (channel_name, user_id) VALUES ('old', '42');
        """)
        original_history = self.query("SELECT * FROM past_broadcasts")

        with self.assertRaises(sqlite3.IntegrityError):
            self.migrate()

        self.assertEqual(self.query("SELECT channel_name FROM streamers ORDER BY channel_name"), [("new",), ("old",)])
        self.assertEqual(self.query("SELECT * FROM past_broadcasts"), original_history)
        self.assertEqual(self.query("PRAGMA foreign_key_list(past_broadcasts)")[0][4], "channel_name")

    def test_unexpected_history_schema_leaves_original_tables_intact(self):
        self.db.execute("ALTER TABLE past_broadcasts ADD COLUMN custom_metadata TEXT")
        with self.assertRaisesRegex(RuntimeError, "Unexpected past_broadcasts schema"):
            self.migrate()
        self.assertIn("channel_name", [row[1] for row in self.query("PRAGMA table_info(user_following)")])
        self.assertIn("custom_metadata", [row[1] for row in self.query("PRAGMA table_info(past_broadcasts)")])
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE name = 'past_broadcasts_new'"), [])
