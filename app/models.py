from sqlalchemy import create_engine, event, Column, Integer, String, Boolean, DateTime, JSON, ForeignKey
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
from sqlalchemy.pool import NullPool
import pytz
from datetime import datetime
import orjson

from streamer_schema import migrate_streamer_schema

Base = declarative_base()


def get_timestamp_utc():
    return round(datetime.now(pytz.utc).timestamp())


class User(Base):
    __tablename__ = 'users'

    id = Column(String, primary_key=True)
    username = Column(String)
    nickname = Column(String)
    lang = Column(String, default='en')
    timezone = Column(Integer, default=0)
    time_range = Column(String, default='00:00-23:59')
    mute_alerts = Column(Boolean, default=False)
    is_show_category = Column(Boolean, default=True)
    reg_date = Column(DateTime, default=get_timestamp_utc)
    menu_id = Column(Integer)
    alerts_count = Column(Integer, default=0)

    following = relationship("UserFollowing", back_populates="user")
    events = relationship("UserEvent", back_populates="user")


class UserFollowing(Base):
    __tablename__ = 'user_following'

    id = Column(Integer, primary_key=True)
    user_id = Column(String, ForeignKey('users.id'))
    streamer_id = Column(String)
    alert_settings = Column(Integer, default=2)  # Binary flags for alert types

    user = relationship("User", back_populates="following")


class UserEvent(Base):
    __tablename__ = 'user_events'

    id = Column(Integer, primary_key=True)
    user_id = Column(String, ForeignKey('users.id'))
    event_type = Column(String)
    event_data = Column(JSON)

    user = relationship("User", back_populates="events")


class Streamer(Base):
    __tablename__ = 'streamers'

    id = Column(String, primary_key=True)  # Stable local key, including for unresolved legacy rows
    platform = Column(String, nullable=False, default='twitch', server_default='twitch', index=True)
    channel_name = Column(String, index=True)  # Current login/slug on the streamer's platform
    user_id = Column(String, index=True)  # Permanent account ID on that platform; legacy rows may share one
    display_name = Column(String)
    last_seen = Column(DateTime)
    previous_logins = Column(JSON)
    previous_display_names = Column(JSON)  # Display names keyed by their former login
    login_current = Column(Boolean)  # False only if a different account has been observed using this login

    temp_info = relationship("TempStreamInfo", back_populates="streamer")


class PastBroadcast(Base):
    __tablename__ = 'past_broadcasts'

    id = Column(Integer, primary_key=True)
    platform = Column(String, nullable=False, default='twitch', server_default='twitch', index=True)
    channel_name = Column(String)  # Login/slug at the time of this broadcast, not a foreign key
    display_name = Column(String)  # Nickname recorded for that login
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    is_full = Column(Boolean)
    stream_id = Column(String)
    user_id = Column(String, index=True)
    avg_viewers = Column(Integer)
    max_viewers = Column(Integer)
    vod_id = Column(String)
    title_history = Column(JSON)  # List of titles
    category_history = Column(JSON)  # List of {"category": timestamp}
    account_history = Column(Boolean)  # New archives use the Twitch ID group; NULL marks historical rows


class TempStreamInfo(Base):
    __tablename__ = 'temp_stream_info'

    id = Column(Integer, primary_key=True)
    platform = Column(String, nullable=False, default='twitch', server_default='twitch')
    streamer_id = Column(String, ForeignKey('streamers.id'), index=True)
    stream_id = Column(String, index=True)  # Twitch broadcast ID shared by all subscriptions to it
    user_login = Column(String)  # Snapshot for this broadcast, independent of the current channel name
    display_name = Column(String)  # Display name that belonged to the recorded login
    is_full = Column(Boolean)
    viewers_data = Column(JSON)  # {avg: float, count: int, max: int}
    title_history = Column(JSON)  # List of titles
    category_history = Column(JSON)  # List of {"category": timestamp}

    streamer = relationship("Streamer", back_populates="temp_info")


class Admin(Base):
    __tablename__ = 'admins'

    id = Column(String, primary_key=True)


class Stat(Base):
    __tablename__ = 'stats'

    id = Column(Integer, primary_key=True)
    name = Column(String, unique=True)
    value = Column(Integer)


class DBConfig(Base):
    __tablename__ = 'config'

    key = Column(String, primary_key=True)
    value = Column(String)


class Database:
    def __init__(self, db_path='./data/bot.db'):
        self.engine = create_engine(
            f'sqlite:///{db_path}',
            poolclass=NullPool,
            query_cache_size=50,
            connect_args={
                'timeout': 30,
                'check_same_thread': False, 
            },
            json_serializer=lambda obj: orjson.dumps(obj).decode("utf-8", errors="ignore")
        )

        @event.listens_for(self.engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA cache_size = -2000")
            cursor.execute("PRAGMA journal_mode = WAL")
            cursor.execute("PRAGMA temp_store = FILE")
            cursor.execute("PRAGMA mmap_size = 0")
            cursor.close()
        
        Base.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            migrate_streamer_schema(connection.exec_driver_sql)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def get_session(self):
        return self.Session()
