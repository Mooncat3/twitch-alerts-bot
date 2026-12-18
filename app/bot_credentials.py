"""Load and migrate bot credentials without exposing their values in errors."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key
from sqlalchemy import delete, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from models import DBConfig

CREDENTIAL_ENV_KEYS = {
    "bot_token": "TELEGRAM_BOT_TOKEN",
    "oauth": "TWITCH_OAUTH",
    "client_id": "TWITCH_CLIENT_ID",
    "client_secret": "TWITCH_CLIENT_SECRET",
    "kick_client_id": "KICK_CLIENT_ID",
    "kick_client_secret": "KICK_CLIENT_SECRET",
}


class CredentialsError(Exception):
    pass


def _read_env_file(path: Path) -> dict[str, str | None]:
    try:
        with path.open(encoding="utf-8-sig") as source:
            return dotenv_values(stream=source, interpolate=False)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise CredentialsError("Could not read the credentials .env file.") from None


def load_credentials(path: Path) -> dict[str, str]:
    values = _read_env_file(path)
    # A refreshed Twitch token on disk must take precedence over its startup environment value.
    return {key: values.get(env_key) or os.getenv(env_key, "") for key, env_key in CREDENTIAL_ENV_KEYS.items()}


def _write_env_file(path: Path, updates: dict[str, str]) -> None:
    try:
        # Stage and verify all updates before replacing the file on the same filesystem.
        with TemporaryDirectory(dir=path.parent, prefix=".env-tmp-") as temp_dir:
            staged = Path(temp_dir) / ".env"
            try:
                original = path.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                original = ""
            staged.touch(mode=0o600)
            staged.write_text(original, encoding="utf-8")
            for key, value in updates.items():
                set_key(staged, key, value)
            saved = _read_env_file(staged)
            if any(saved.get(key) != value for key, value in updates.items()):
                raise CredentialsError("Could not verify credentials in the .env file.")
            with staged.open("r+b") as stream:
                os.fsync(stream.fileno())
            staged.replace(path)
    except (OSError, ValueError):
        raise CredentialsError("Could not write credentials to the .env file.") from None


def migrate_credentials(engine: Engine, path: Path) -> None:
    """Move legacy config rows once, keeping them intact if the file write fails."""
    try:
        with engine.begin() as connection:
            # Serialize startup migrations before reading either credential store.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            if not inspect(connection).has_table(DBConfig.__tablename__):
                return
            legacy_keys = DBConfig.key.in_(tuple(CREDENTIAL_ENV_KEYS))
            rows = connection.execute(select(DBConfig.key, DBConfig.value).where(legacy_keys)).all()
            if not rows:
                return

            configured = _read_env_file(path)
            updates = {}
            for key, legacy_value in rows:
                env_key = CREDENTIAL_ENV_KEYS[key]
                if legacy_value and not configured.get(env_key):
                    updates[env_key] = legacy_value
            if updates:
                _write_env_file(path, updates)

            connection.exec_driver_sql("PRAGMA secure_delete = ON")
            connection.execute(delete(DBConfig).where(legacy_keys))
    except (SQLAlchemyError, UnicodeError):
        raise CredentialsError("Could not migrate legacy credentials from SQLite.") from None


def save_twitch_oauth(path: Path, token: object) -> None:
    if not isinstance(token, str) or not token.strip() or "\n" in token or "\r" in token:
        raise CredentialsError("Twitch did not return a valid OAuth token.")
    _write_env_file(path, {CREDENTIAL_ENV_KEYS["oauth"]: token})
