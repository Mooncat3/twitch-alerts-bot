import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dotenv import dotenv_values, set_key
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from models import DBConfig, Database
from bot_credentials import (
    CREDENTIAL_ENV_KEYS, CredentialsError, load_credentials, migrate_credentials, save_twitch_oauth,
)


class BotCredentialsTests(unittest.TestCase):
    def setUp(self):
        env_patch = patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for key in CREDENTIAL_ENV_KEYS.values():
            os.environ.pop(key, None)

        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        directory = Path(temp_dir.name)
        self.env_file = directory / ".env"
        self.engine = Database(db_path=directory / "bot.db").engine
        self.addCleanup(self.engine.dispose)

    def seed_config(self, **values):
        with self.engine.begin() as connection:
            connection.execute(DBConfig.__table__.insert(), [
                {"key": key, "value": value} for key, value in values.items()
            ])

    def db_config(self):
        with self.engine.connect() as connection:
            return dict(connection.execute(select(DBConfig.key, DBConfig.value)).all())

    def test_preserves_existing_values_and_only_removes_legacy_keys(self):
        self.env_file.write_text(
            "TWITCH_CLIENT_ID=chosen-id\n# Keep this comment\nOTHER=value\nTWITCH_OAUTH=\n",
            encoding="utf-8-sig",
        )
        self.seed_config(bot_token="legacy-telegram-token", oauth="legacy-token", client_id="legacy-id",
                         client_secret="fake ${literal} # value", update_time="30")

        migrate_credentials(self.engine, self.env_file)

        self.assertEqual(load_credentials(self.env_file), {
            "bot_token": "legacy-telegram-token",
            "oauth": "legacy-token", "client_id": "chosen-id", "client_secret": "fake ${literal} # value",
            "kick_client_id": "", "kick_client_secret": "",
        })
        self.assertEqual(self.db_config(), {"update_time": "30"})
        self.assertEqual(dotenv_values(self.env_file)["TWITCH_CLIENT_ID"], "chosen-id")
        self.assertIn("# Keep this comment\nOTHER=value\n", self.env_file.read_text(encoding="utf-8"))
        migrated = self.env_file.read_bytes()
        migrate_credentials(self.engine, self.env_file)
        self.assertEqual(self.env_file.read_bytes(), migrated)

    def test_migrates_telegram_token_after_twitch_credentials_are_already_migrated(self):
        self.env_file.write_text("TWITCH_OAUTH=current-token\nTELEGRAM_BOT_TOKEN=\n", encoding="utf-8")
        self.seed_config(bot_token="legacy-telegram-token", update_time="30")

        migrate_credentials(self.engine, self.env_file)

        self.assertEqual(dotenv_values(self.env_file), {
            "TWITCH_OAUTH": "current-token", "TELEGRAM_BOT_TOKEN": "legacy-telegram-token",
        })
        self.assertEqual(load_credentials(self.env_file)["bot_token"], "legacy-telegram-token")
        self.assertEqual(self.db_config(), {"update_time": "30"})

    def test_keeps_preconfigured_telegram_token(self):
        self.env_file.write_text("TELEGRAM_BOT_TOKEN=configured-telegram-token\n", encoding="utf-8")
        original = self.env_file.read_bytes()
        self.seed_config(bot_token="legacy-telegram-token")

        migrate_credentials(self.engine, self.env_file)

        self.assertEqual(self.env_file.read_bytes(), original)
        self.assertEqual(self.db_config(), {})

    def test_creates_file_without_copying_process_environment_values(self):
        self.seed_config(oauth="legacy-token", client_id="legacy-id", client_secret=None)
        os.environ["TWITCH_CLIENT_SECRET"] = "injected-secret"
        os.environ["TELEGRAM_BOT_TOKEN"] = "injected-telegram-token"

        migrate_credentials(self.engine, self.env_file)

        file_values = dotenv_values(self.env_file)
        self.assertNotIn("TWITCH_CLIENT_SECRET", file_values)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", file_values)
        self.assertEqual(load_credentials(self.env_file), {
            "bot_token": "injected-telegram-token",
            "oauth": "legacy-token", "client_id": "legacy-id", "client_secret": "injected-secret",
            "kick_client_id": "", "kick_client_secret": "",
        })
        self.assertEqual(self.db_config(), {})

    def test_missing_table_is_a_no_op(self):
        DBConfig.__table__.drop(self.engine)
        migrate_credentials(self.engine, self.env_file)
        self.assertFalse(self.env_file.exists())

    def test_failed_write_preserves_database_and_existing_file(self):
        self.env_file.write_text("OTHER=value\n", encoding="utf-8")
        legacy = {"bot_token": "legacy-telegram-token", "oauth": "legacy-token", "client_id": "legacy-id"}
        self.seed_config(**legacy)

        written = []

        def fail_on_second_key(path, key, value, **kwargs):
            if written:
                raise OSError("simulated write error")
            written.append(set_key(path, key, value, **kwargs))

        with patch("bot_credentials.set_key", side_effect=fail_on_second_key):
            with self.assertRaisesRegex(CredentialsError, "Could not write"):
                migrate_credentials(self.engine, self.env_file)

        self.assertEqual(self.db_config(), legacy)
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), "OTHER=value\n")

    def test_refreshed_token_takes_precedence_over_process_value(self):
        self.env_file.write_text(
            "TELEGRAM_BOT_TOKEN=configured-telegram-token\nTWITCH_CLIENT_ID=existing-id\n", encoding="utf-8",
        )
        os.environ["TWITCH_OAUTH"] = "injected-token"
        os.environ["TWITCH_CLIENT_SECRET"] = "injected-secret"
        self.assertEqual(load_credentials(self.env_file)["oauth"], "injected-token")

        save_twitch_oauth(self.env_file, "refreshed-token")

        self.assertEqual(load_credentials(self.env_file), {
            "bot_token": "configured-telegram-token",
            "oauth": "refreshed-token", "client_id": "existing-id", "client_secret": "injected-secret",
            "kick_client_id": "", "kick_client_secret": "",
        })
        self.assertEqual(self.db_config(), {})

    def test_invalid_token_does_not_replace_current_token(self):
        self.env_file.write_text("TWITCH_OAUTH=current-token\n", encoding="utf-8")
        with self.assertRaises(CredentialsError):
            save_twitch_oauth(self.env_file, None)
        self.assertEqual(load_credentials(self.env_file)["oauth"], "current-token")


if __name__ == "__main__":
    unittest.main()
