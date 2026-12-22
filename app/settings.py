import logging
import os
import pathlib
import sys
from pytz import timezone
from models import *
import orjson
from bot_credentials import CREDENTIAL_ENV_KEYS, load_credentials, migrate_credentials, save_twitch_oauth
from platforms import DEFAULT_USER_PATTERNS, KICK, StreamObject, TWITCH

APP_DIR = pathlib.Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
LOCALES_DIR = APP_DIR / "locales"
CREDENTIALS_ENV_FILE = APP_DIR / (os.getenv("CREDENTIALS_ENV_FILE") or os.getenv("TWITCH_ENV_FILE") or ".env")
db = Database(db_path=DATA_DIR / "bot.db")
migrate_credentials(db.engine, CREDENTIALS_ENV_FILE)


def load_languages():
    languages = {}
    for path in sorted(LOCALES_DIR.glob("*.json")):
        with path.open(encoding="utf-8") as source:
            document = orjson.loads(source.read())
        code = document.get("locale") or path.stem
        messages = document.get("messages") or {}
        languages[code] = {
            "flag": document.get("flag", ""),
            "name": document.get("name", code),
            **messages,
        }
    return languages


class AlertObject:
    def __init__(self, user_id, text, channel_name, change_data, url_button=None):
        self.user_id = user_id
        self.text = text
        self.channel_name = channel_name
        self.change_data = change_data
        self.log_data = f"{get_user_name(user_id)}: {channel_name} - {change_data}"
        self.url_button = url_button


class MessageObject:
    def __init__(self, operation, user_id, text, markup=None, is_bold=False, photo=None, message_id=None, kwargs=None):
        self.operation = operation
        self.user_id = user_id
        self.text = text
        self.markup = markup
        self.is_bold = is_bold
        self.photo = photo
        self.message_id = message_id
        self.kwargs = {} if kwargs is None else kwargs
        self.user_name = get_user_name(user_id)


class Config:
    def __init__(self):
        self.absolute_path = str(APP_DIR)
        self.data_folder = str(DATA_DIR)
        credentials = load_credentials(CREDENTIALS_ENV_FILE)
        self.bot_token = credentials["bot_token"]
        self.oauth = credentials["oauth"]
        self.client_id = credentials["client_id"]
        self.client_secret = credentials["client_secret"]
        self.kick_client_id = credentials["kick_client_id"]
        self.kick_client_secret = credentials["kick_client_secret"]

        session = db.get_session()
        try:
            db_settings = session.query(DBConfig).filter(DBConfig.key.not_in(tuple(CREDENTIAL_ENV_KEYS)))
            config_data = {row.key: row.value for row in db_settings}

            self.update_time = int(config_data.get("update_time", 30))
            self.streamers_in_page = int(config_data.get("streamers_in_page", 10))
            self.stream_titles_in_page = int(config_data.get("stream_titles_in_page", 25))
            self.streamers_limit_by_user = int(config_data.get("streamers_limit_by_user", 15))
            self.webhook_url = config_data.get("webhook_url", "")
            self.webhook_path = config_data.get("webhook_path", "")
            self.twitch_user_pattern = config_data.get("twitch_user_pattern", DEFAULT_USER_PATTERNS[TWITCH])
            self.kick_user_pattern = config_data.get("kick_user_pattern", DEFAULT_USER_PATTERNS[KICK])
            self.time_range_pattern = config_data.get("time_range_pattern",
                                                      r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5]["
                                                      r"0-9]$")
            self.url_stream = config_data.get("url_stream", "https://api.twitch.tv/helix/streams")
            self.url_users = config_data.get("url_users", "https://api.twitch.tv/helix/users")
            self.url_token = config_data.get("url_token", "https://id.twitch.tv/oauth2/token")
            self.url_videos = config_data.get("url_videos", "https://api.twitch.tv/helix/videos")
            self.url_kick_api = config_data.get("url_kick_api", "https://api.kick.com/public/v1")
            self.url_kick_videos = config_data.get("url_kick_videos", "https://kick.com/api/v2/channels/{slug}/videos")
            self.url_kick_token = config_data.get("url_kick_token", "https://id.kick.com/oauth/token")
            self.main_events = config_data.get("main_events", ["in_streamer_list"])

            self.logs = config_data.get("logs", "")
            self.user_info = config_data.get("user_info", "")

            self.language = load_languages()

            self.stop_registration = bool(int(config_data.get("stop_registration", 0)))

            self.admins = [str(admin.id) for admin in session.query(Admin).all()]

            stats = {stat.name: stat.value for stat in session.query(Stat).all()}
            self.total_alerts = stats.get("total_alerts", 0)

        finally:
            session.close()

        self.params_to_get_oauth = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials"
        }
        self.head = {
            "Authorization": f"Bearer {self.oauth}",
            "Client-Id": self.client_id
        }
        self.kick_params_to_get_token = {
            "client_id": self.kick_client_id,
            "client_secret": self.kick_client_secret,
            "grant_type": "client_credentials"
        }

    def user_pattern(self, platform):
        return self.kick_user_pattern if platform == KICK else self.twitch_user_pattern

    def kick_configured(self):
        return bool(self.kick_client_id and self.kick_client_secret)

    def set_oauth(self, token):
        save_twitch_oauth(CREDENTIALS_ENV_FILE, token)
        self.oauth = token
        self.head["Authorization"] = f"Bearer {token}"

    def update_config(self):
        self.__init__()


def get_user_name(user_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user and user.username:
            return f"@{user.username}"
        return user_id
    finally:
        session.close()


def deserialize_func(x):
    return orjson.loads(x)


config = Config()
sys.stderr = open(f"{config.data_folder}/errors.log", "a")
tz = timezone("Europe/Moscow")
logging.Formatter.converter = lambda *args_converter: datetime.now(tz=tz).timetuple()
logging.basicConfig(
    level=logging.INFO,
    filename=f"{config.data_folder}/py_log.log",
    filemode="a",
    format="%(asctime)s %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    encoding="UTF-8"
)
logging.getLogger("aiogram").setLevel(logging.WARNING)

streams = {}
users_to_delete_queue = []
messages_queue = []
