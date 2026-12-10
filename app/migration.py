import os
from models import *
from stream_tracking import choose_tracking_snapshot, fill_missing_tracking
from streamer_view import display_name_for_login, normalize_display_name, remember_previous_login


def load_json(file_path):
    if os.path.exists(file_path):
        with open(file_path, 'r', encoding='utf-8') as f:
            return orjson.loads(f.read())
    return {}


def import_temp_stream_info(session, snapshots, streamer_info):
    for channel_name, data in snapshots.items():
        streamer_id = str(data.get('streamer_id') or channel_name)
        login = data.get('user_login') or channel_name
        stream_id = str(data['stream_id']) if data.get('stream_id') else None
        existing = session.query(TempStreamInfo).filter_by(streamer_id=streamer_id).all()
        tracking = choose_tracking_snapshot(existing, stream_id=stream_id)
        if tracking is None:
            if session.get(Streamer, streamer_id) is None:
                session.add(Streamer(id=streamer_id, channel_name=login))
            tracking = TempStreamInfo(streamer_id=streamer_id)
            session.add(tracking)

        fill_missing_tracking(
            tracking,
            stream_id=stream_id,
            user_login=login,
            display_name=normalize_display_name(data.get('display_name'))
            or normalize_display_name(streamer_info.get(login, {}).get('display_name')),
            is_full=bool(data['full']) if data.get('full') is not None else None,
            viewers_data={'avg': data.get('viewers'), 'count': data.get('n_viewers'), 'max': data.get('max_viewers')},
            title_history=data.get('title_history'),
            category_history=data.get('history'),
        )


def migrate_data():
    # Инициализация базы данных
    db = Database(db_path="./migration_data/bot.db")
    session = db.get_session()

    try:
        # Миграция users.json
        users_path = os.path.join('migration_data', 'users.json')
        users_data = load_json(users_path)
        if users_data:
            for user_id, user_data in users_data.items():
                user = User(
                    id=user_id,
                    username=user_data.get('username', None),
                    nickname=user_data.get('nickname', None),
                    lang=user_data.get('lang', 'en'),
                    timezone=user_data.get('timezone', 0),
                    time_range=user_data.get('time', '00:00-23:59'),
                    mute_alerts=bool(user_data.get('mute_alerts', False)),
                    is_show_category=bool(user_data.get('is_show_category', True)),
                    reg_date=datetime.fromtimestamp(user_data.get('reg_date', 0), tz=pytz.utc),
                    menu_id=user_data.get('menu_id', 0),
                    alerts_count=0
                )
                session.merge(user)

                # Миграция подписок пользователя
                if 'following' in user_data:
                    for channel_name, alert_settings in user_data['following'].items():
                        if session.get(Streamer, channel_name) is None:
                            session.add(Streamer(id=channel_name, channel_name=channel_name))
                        following = UserFollowing(
                            user_id=user_id,
                            streamer_id=channel_name,
                            alert_settings=alert_settings
                        )
                        session.merge(following)

                # Миграция событий пользователя
                if 'events' in user_data:
                    for event_type, event_arg in user_data['events'].items():
                        event = UserEvent(
                            user_id=user_id,
                            event_type=event_type,
                            event_data={'arg': event_arg}
                        )
                        session.merge(event)

            print(f"Migrated users.json: {len(users_data)} users")

        # Миграция streamers_info.json
        streamers_info_path = os.path.join('migration_data', 'streamers_info.json')
        streamers_info_data = load_json(streamers_info_path)
        if streamers_info_data:
            for channel_name, streamer_data in streamers_info_data.items():
                streamer = session.get(Streamer, channel_name)
                if streamer is None:
                    streamer = Streamer(id=channel_name, channel_name=channel_name)
                    session.add(streamer)
                imported_display = normalize_display_name(streamer_data.get('display_name'))
                if (streamer.channel_name or '').lower() != channel_name.lower():
                    remember_previous_login(streamer, channel_name, imported_display)
                elif not streamer.display_name:
                    streamer.display_name = imported_display
                if streamer.last_seen is None and streamer_data.get('timestamp') is not None:
                    streamer.last_seen = datetime.fromtimestamp(streamer_data['timestamp'], tz=pytz.utc)

                # Миграция прошлых трансляций
                if 'past_broadcasts' in streamer_data:
                    for broadcast_data in streamer_data['past_broadcasts']:
                        vod_id = None
                        if "vod_id" in broadcast_data:
                            vod_id = broadcast_data["vod_id"] if broadcast_data["vod_id"] is not None else "-1"

                        recorded_login = broadcast_data.get('channel_name') or broadcast_data.get('user_login') or channel_name
                        broadcast = PastBroadcast(
                            channel_name=recorded_login,
                            display_name=normalize_display_name(broadcast_data.get('display_name'))
                            or display_name_for_login(recorded_login, channel_name, imported_display),
                            start_time=datetime.fromtimestamp(broadcast_data['start'], tz=pytz.utc),
                            end_time=datetime.fromtimestamp(broadcast_data['end'], tz=pytz.utc),
                            is_full=bool(broadcast_data.get("full")),
                            stream_id=broadcast_data.get('stream_id'),
                            user_id=broadcast_data.get('user_id'),
                            avg_viewers=broadcast_data.get('viewers', 0),
                            max_viewers=broadcast_data.get('max_viewers', 0),
                            vod_id=vod_id,
                            title_history=broadcast_data.get('title_history', []),
                            category_history=broadcast_data.get('history', [])
                        )
                        session.merge(broadcast)

            print(f"Migrated streamers_info.json: {len(streamers_info_data)} streamers")

        # Миграция temp_stream_info.json
        temp_stream_info_path = os.path.join('migration_data', 'temp_stream_info.json')
        temp_stream_info_data = load_json(temp_stream_info_path)
        if temp_stream_info_data:
            import_temp_stream_info(session, temp_stream_info_data, streamers_info_data)
            print(f"Migrated temp_stream_info.json: {len(temp_stream_info_data)} temp infos")

        language_path = os.path.join('migration_data', 'language.json')
        languages_data = load_json(language_path)
        if languages_data:
            # Переносим данные
            for code, content in languages_data.items():
                lang = Language(
                    code=code,
                    flag=content.get("flag", ""),
                    name=content.get("name", ""),
                    data={k: v for k, v in content.items() if k not in ("flag", "name")}
                )
                session.merge(lang)  # merge чтобы перезаписывать при повторном запуске

        session.commit()
        print("Migration completed successfully!")

    except Exception as e:
        session.rollback()
        print(f"Migration failed: {str(e)}")
    finally:
        session.close()


if __name__ == "__main__":
    print("Starting migration from JSON to SQLite...")
    migrate_data()
    input()
