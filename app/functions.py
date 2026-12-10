import re
import math
from datetime import timedelta
from time import gmtime, strftime
from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dateutil.relativedelta import relativedelta
from settings import *
from models import *
import iso8601
from aiogram import html
from bot_credentials import CREDENTIAL_ENV_KEYS
from streamer_identity import broadcast_history, followed_streamers, register_resolved_streamer


def delete_several_indexes_from_list(lst, indexes):
    for i in range(len(indexes)):
        index = indexes[i]
        if index < len(lst):
            del lst[index]
            indexes = [e - 1 for e in indexes]


def get_channel_names(streamer_id):
    with db.get_session() as session:
        streamer = session.get(Streamer, streamer_id)
        if streamer:
            login = streamer.channel_name if streamer.user_id else None
            return login, streamer.display_name or streamer.channel_name or streamer_id
    return None, streamer_id


def prettier_nicknames(streamer_id):
    return get_channel_names(streamer_id)[1]


def format_number(number, separator=" "):
    number = str(number)
    result = ""
    for i, digit in enumerate(number[::-1]):
        if i % 3 == 0:
            result += separator
        result += digit
    return result[::-1][:-1]


def calc_avg(number, current_avg, count):
    return (current_avg * count + number) / (count + 1)


def create_back(user_lang, settings=False):
    if settings:
        return InlineKeyboardButton(text=f"⬅️ {user_lang['return_to_settings']}", callback_data="settings")
    return InlineKeyboardButton(text=f"⬅️ {user_lang['return_to_menu']}", callback_data="menu")


def back_markup(user_lang, add_settings=False):
    markup = InlineKeyboardBuilder()
    if add_settings:
        markup.row(create_back(user_lang, settings=True))
    markup.row(create_back(user_lang))
    return markup


def get_user_lang(user_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user and user.lang in config.language:
            return config.language[user.lang]
        return config.language["en"]
    finally:
        session.close()


def get_page(_list, page, count=None):
    if page is None:
        return _list
    if count is None:
        count = config.streamers_in_page
    return _list[((page - 1) * count):(page * count)]


def get_user_list(user_id, page=None):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            following = {f.streamer_id: f.alert_settings for f in user.following}
            if page is not None:
                following_keys = list(following.keys())
                following_keys_page = get_page(following_keys, page)
                following = {k: following[k] for k in following_keys_page}
            return following
        return {}
    finally:
        session.close()


def get_number_of_user_streamers(user_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            return len(user.following)
        return 0
    finally:
        session.close()


def number_to_max_page(number):
    if number < 1:
        return 1
    return math.ceil(number / config.streamers_in_page)


def get_user_max_pages(user_id):
    return number_to_max_page(get_number_of_user_streamers(user_id))


def is_admin(user_id):
    return str(user_id) in config.admins


def create_edit_buttons(user_id, page):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return []

        user_following = session.query(UserFollowing).filter(UserFollowing.user_id == user_id).all()
        user_dict = get_page(user_following, page)

        result_list = []
        cols = get_user_lang(user_id)["edit_alerts_text"].split("\n")

        for index, following in enumerate(user_dict):
            if index % config.streamers_in_page == 0:
                buttons_header = [InlineKeyboardButton(text="⠀", callback_data="|")]
                for col in cols:
                    buttons_header.append(InlineKeyboardButton(text=col, callback_data="|"))
                result_list.append(buttons_header)

            b_list = [InlineKeyboardButton(text=prettier_nicknames(following.streamer_id), callback_data="|")]
            for i, value in enumerate(bin_to_list(following.alert_settings)):
                b_list.append(InlineKeyboardButton(text=get_state(value),
                                                   callback_data=f"edit_alert|{following.streamer_id}|{i}|{page}"))
            result_list.append(b_list)
        return result_list
    finally:
        session.close()


def get_state(value):
    return "✅" if value else "❌"


def bin_to_list(value):
    cols = config.language["en"]["edit_alerts_text"].split("\n")
    bin_value = bin(int(value))[2:]
    while len(bin_value) < len(cols):
        bin_value = "0" + bin_value
    result = [int(e) for e in bin_value]
    return result


def list_to_bin(value):
    result = "".join(map(str, value))
    return int(result, 2)


def split_time_range(time):
    time = time.split("-")
    date1 = datetime.strptime(time[0], "%H:%M")
    date2 = datetime.strptime(time[1], "%H:%M")
    return date1, date2


def in_time_range(time):
    date1, date2 = split_time_range(time)
    date2 += timedelta(seconds=59, milliseconds=990)
    date_now = datetime.now(pytz.utc)
    date_now = datetime.strptime(str(timedelta(hours=date_now.hour,
                                               minutes=date_now.minute,
                                               seconds=date_now.second)), "%H:%M:%S")
    if date_now < date1:
        date_now += timedelta(days=1)
    if date1 > date2:
        date2 += timedelta(days=1)
    return date1 <= date_now <= date2


def change_timezone(time, timezone_num, back=False):
    date1, date2 = split_time_range(time)
    if back:
        date1 += timedelta(hours=timezone_num)
        date2 += timedelta(hours=timezone_num)
    else:
        date1 -= timedelta(hours=timezone_num)
        date2 -= timedelta(hours=timezone_num)
    return f"{datetime.strftime(date1, '%H:%M')}-{datetime.strftime(date2, '%H:%M')}"


def format_h_m_s(seconds):
    hours = int(seconds // 3600)
    duration = strftime("%M:%S", gmtime(seconds))
    return f"{hours:02d}:{duration}"


def timestamp_to_duration(timestamp):
    if timestamp == 0:
        return "00:00:00"
    duration = get_timestamp_utc() - timestamp
    return format_h_m_s(duration)


def timestamp_to_date(timestamp, to_timezone=0):
    d = datetime.fromtimestamp(timestamp, tz=pytz.utc)
    d += timedelta(hours=to_timezone)
    result_format = "%H:%M:%S UTC, %d %b %Y" if to_timezone == 0 else "%H:%M:%S, %d %b %Y"
    return d.strftime(result_format)


def update_last_seen_nicknames(streams_past, followed_ids):
    with db.get_session() as session:
        for streamer_id, stream in streams.items():
            previous = streams_past.get(streamer_id)
            if previous and previous.online and not stream.online:
                streamer = session.get(Streamer, streamer_id)
                if streamer:
                    streamer.last_seen = datetime.now(pytz.utc)

        for streamer in session.query(Streamer).filter(Streamer.last_seen.is_not(None)):
            if streamer.id not in followed_ids:
                streamer.last_seen = None
        session.commit()


def update_alerts_count(user_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            user.alerts_count = (user.alerts_count or 0) + 1
            session.commit()

        stat = session.query(Stat).filter(Stat.name == "total_alerts").first()
        if not stat:
            stat = Stat(name="total_alerts", value=1)
            session.add(stat)
        else:
            stat.value += 1
        session.commit()
    finally:
        session.close()


def update_category_history(streams_past, changes):
    with db.get_session() as session:
        for streamer_id in streams_past.keys() | streams.keys():
            previous = streams_past.get(streamer_id)
            stream = streams.get(streamer_id)
            temp_info = session.query(TempStreamInfo).filter_by(streamer_id=streamer_id).first()
            if (temp_info and previous and previous.online and stream is not None
                    and temp_info.stream_id == previous.stream_id != stream.stream_id):
                archive_broadcast(session, temp_info, previous)
            if not stream or not stream.online:
                if temp_info:
                    session.delete(temp_info)
                continue

            timestamp = get_timestamp_utc()
            if temp_info is None or temp_info.stream_id != stream.stream_id:
                if temp_info:
                    session.delete(temp_info)
                saw_start = "go_online" in changes.get(streamer_id, ())
                temp_info = TempStreamInfo(streamer_id=streamer_id, stream_id=stream.stream_id,
                                           user_login=stream.user_login, is_full=saw_start)
                session.add(temp_info)
                if saw_start:
                    timestamp = stream.timestamp_start
            else:
                stream.user_login = temp_info.user_login or stream.user_login

            categories = temp_info.category_history or []
            if not categories or stream.category not in categories[-1]:
                temp_info.category_history = [*categories, {stream.category: timestamp}]
            titles = temp_info.title_history or []
            if not titles or (stream.title and stream.title != titles[-1]):
                temp_info.title_history = [*titles, stream.title]

            viewers = stream.viewers_int
            stats = temp_info.viewers_data or {"avg": 0, "count": 0, "max": 0}
            temp_info.viewers_data = {
                "avg": round(calc_avg(viewers, stats["avg"], stats["count"]), 4),
                "count": stats["count"] + 1,
                "max": max(viewers, stats["max"]),
            }
        session.commit()


def get_indent(is_now):
    if is_now:
        return " " * 10
    return ""


def parse_category_history(streamer_id, data, timestamp_start=None, timestamp_end=None):
    is_now = timestamp_start is None
    is_full = data.is_full

    if timestamp_start is None:
        timestamp_start = streams[streamer_id].timestamp_start
    if timestamp_end is None:
        timestamp_end = get_timestamp_utc()

    text = "<i>" if is_full else f"<i>\n{get_indent(is_now)}. . ."
    prev_durations = 0
    history = data.category_history

    for i, d in enumerate(history):
        category_name = list(d.keys())[0]
        text += f"\n{get_indent(is_now)}"

        if i == len(history) - 1:
            timestamp = timestamp_end
            if is_full:
                timestamp -= timestamp_start + prev_durations - (d[category_name] or 0)
            if is_now:
                text += "➡️ "
        else:
            timestamp = list(history[i + 1].values())[0]

        duration = timestamp - (d[category_name] or 0)
        prev_durations += duration
        duration = format_h_m_s(duration)

        if i == 0 and not is_full:
            duration = "no data"
        text += f"{category_name} [{duration}]"
    return f"{text}</i>"


def get_online(is_online):
    if is_online is None:
        return ""
    return "🔴 " if is_online else "⚫ "


def paginator_to_aiogram_markup(paginator):
    markup = InlineKeyboardBuilder()
    if paginator.markup is not None:
        buttons = deserialize_func(paginator.markup)["inline_keyboard"]
        for element in buttons:
            buttons_row = [InlineKeyboardButton(text=e["text"], callback_data=e["callback_data"]) for e in element]
            markup.row(*buttons_row)
    return markup.as_markup()


def create_channel_postfix(streamer_id, user_id):
    user_lang = get_user_lang(user_id)

    if streamer_id in streams:
        stream_data = streams[streamer_id]
        duration = timestamp_to_duration(stream_data.timestamp_start)

        session = db.get_session()
        try:
            user = session.query(User).filter(User.id == user_id).first()
            if stream_data.online and user and user.is_show_category:
                result = f" | ⌛ {duration} | 👤 {stream_data.viewers_str}\n"
                temp_info = session.query(TempStreamInfo).filter(TempStreamInfo.streamer_id == streamer_id).first()
                if temp_info:
                    result += f"{parse_category_history(streamer_id, temp_info)}\n"
            elif stream_data.online:
                result = f" | {stream_data.category} | ⌛ {duration} | 👤 {stream_data.viewers_str}\n"
            else:
                result = last_seen(streamer_id, user_lang)
        finally:
            session.close()
    else:
        result = f" — {user_lang['not_checked']}"
    return result


def create_user_list(user_id, page=None):
    user_list = get_user_list(user_id)

    streamers_dataset = {streamer_id: streams[streamer_id] if streamer_id in streams else StreamObject(online=None)
                         for streamer_id in user_list}

    streamers_online = set(k for k, v in streamers_dataset.items() if v.online)
    streamers_offline_with_seen = set(k for k, v in streamers_dataset.items() if v.online is not None and not v.online
                                      and last_seen_condition(k))
    streamers_offline = set(streamers_dataset.keys()).difference(streamers_online.union(streamers_offline_with_seen))

    streamers_online = sorted(list(streamers_online), key=lambda k: streamers_dataset[k].viewers_int, reverse=True)
    streamers_offline_with_seen = sorted(list(streamers_offline_with_seen), key=lambda k: get_delta_last_seen(k)[1])
    streamers_offline = sorted(list(streamers_offline))

    streamers_data_list = streamers_online + streamers_offline_with_seen + streamers_offline
    streamers_data_list = get_page(streamers_data_list, page)

    streamers_list = [(f"\n{create_channel_link(e, streamers_dataset[e].online)}"
                       f"{create_channel_postfix(e, user_id)}") for e in streamers_data_list]
    return streamers_list


def create_past_broadcasts_list(user_id, page):
    user_list = get_user_list(user_id)
    session = db.get_session()
    try:
        result_list = []
        for element in user_list:
            count = broadcast_history(session, element).count()
            if count > 0:
                result_list.append(
                    InlineKeyboardButton(
                        text=f"{prettier_nicknames(element)} ({count})",
                        callback_data=f"past_broadcasts|{element}|{page}|{count}"
                    )
                )
        return get_page(result_list, page)
    finally:
        session.close()


def format_time(delta, seconds, user_lang):
    if seconds < 60:
        return f"{seconds} {user_lang['seconds']}"
    elif seconds < 3600:
        return f"{delta.minutes} {user_lang['minutes']} {delta.seconds} {user_lang['seconds']}"
    elif seconds < 86400:
        return f"{delta.hours} {user_lang['hours']} {delta.minutes} {user_lang['minutes']}"
    elif (delta.years * 12) + delta.months == 0:
        return f"{delta.days} {user_lang['days']} {delta.hours} {user_lang['hours']}"
    elif delta.years == 0:
        return f"{delta.months} {user_lang['months']} {delta.days} {user_lang['days']}"
    return f"{delta.years} {user_lang['years']} {delta.months} {user_lang['months']}"


def last_seen_condition(streamer_id):
    session = db.get_session()
    try:
        streamer = session.get(Streamer, streamer_id)
        return (streamer and streamer.last_seen is not None and
                streamer_id in streams and not streams[streamer_id].online)
    finally:
        session.close()


def get_delta_last_seen(streamer_id):
    if last_seen_condition(streamer_id):
        session = db.get_session()
        try:
            streamer = session.get(Streamer, streamer_id)
            date_now = datetime.now(pytz.utc)
            _last_seen = streamer.last_seen.replace(tzinfo=pytz.utc)
            delta = date_now - _last_seen
            return relativedelta(date_now, _last_seen), delta.total_seconds()
        finally:
            session.close()
    else:
        return relativedelta(), None


def last_seen(streamer_id, user_lang):
    delta, total_seconds = get_delta_last_seen(streamer_id)
    if total_seconds is not None:
        return f" — {format_time(delta, round(total_seconds), user_lang)} {user_lang['ago']}"
    else:
        return ""


def filter_channels(channels_list):
    channels_list_filtered = []
    for chan in channels_list:
        filter_re = re.fullmatch(config.twitch_user_pattern, chan)
        if filter_re is not None:
            channels_list_filtered.append(filter_re.string)
    return channels_list_filtered


def get_followed_streamers():
    with db.get_session() as session:
        return followed_streamers(session)


def create_user_info(user_id, admin_id):
    session = db.get_session()
    try:
        admin_tz = session.query(User).filter(User.id == admin_id).first().timezone

        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return "User not found"

        reg_date = timestamp_to_date(user.reg_date.replace(tzinfo=pytz.utc).timestamp(),
                                     admin_tz) if user.reg_date else "-"

        following_info = []
        for follow in user.following:
            login, display = get_channel_names(follow.streamer_id)
            following_info.append(f"{login or display}: {bin_to_list(follow.alert_settings)}")

        user_info = config.user_info.format(
            user.id,
            get_user_name(user.id),
            user.nickname or "-",
            reg_date,
            user.lang or "-",
            get_user_events(user.id),
            user.mute_alerts,
            user.alerts_count or 0,
            "\n".join(following_info)
        )
        user_info += f"\n\n{''.join(create_user_list(user.id))}"
        return user_info
    finally:
        session.close()


def add_to_changes(changes, streamer_id, change_name):
    if streamer_id in changes:
        changes[streamer_id].append(change_name)
    else:
        changes.update({streamer_id: [change_name]})


def check_changes(streams_past):
    changes = {}
    for streamer_id, stream in streams.items():
        if streamer_id in streams_past and stream.online:
            if stream.stream_id != streams_past[streamer_id].stream_id:
                add_to_changes(changes, streamer_id, "go_online")
            if stream.category != streams_past[streamer_id].category and streams_past[streamer_id].category:
                add_to_changes(changes, streamer_id, "change_category")
            if stream.title != streams_past[streamer_id].title and streams_past[streamer_id].title:
                add_to_changes(changes, streamer_id, "change_stream_name")
    return changes


def reset_user_events(user_id, message_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            main_message = is_main_message(user_id, message_id)
            for event in user.events:
                if event.event_type not in config.main_events or main_message:
                    session.delete(event)
            session.commit()
    finally:
        session.close()


def add_event_to_user(user_id, event, arg=1, message_id=None):
    if event in config.main_events and not is_main_message(user_id, message_id):
        return
    reset_user_events(user_id, message_id)

    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            new_event = UserEvent(user_id=user_id, event_type=event, event_data={"arg": arg})
            session.add(new_event)
            session.commit()
    finally:
        session.close()


def get_user_events(user_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            return {e.event_type: e.event_data.get("arg", 1) for e in user.events}
        return {}
    finally:
        session.close()


def is_main_message(user_id, message_id):
    if message_id is None:
        return True
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        return user and str(user.menu_id) == str(message_id)
    finally:
        session.close()


def update_username(from_user):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == str(from_user.id)).first()
        if user:
            first_name = "" if from_user.first_name is None else from_user.first_name
            last_name = "" if from_user.last_name is None else f" {from_user.last_name}"
            user.username = from_user.username
            user.nickname = f"{first_name}{last_name}"
            session.commit()
    finally:
        session.close()


def add_channels_to_user(user_id, twitch_users):
    added_channels = []
    is_limit = False
    with db.get_session() as session:
        if session.get(User, user_id) is None:
            return [], False

        is_user_admin = is_admin(user_id)
        user_follows = session.query(UserFollowing).filter_by(user_id=user_id)
        for twitch_user in twitch_users:
            streamer = register_resolved_streamer(session, twitch_user)
            if user_follows.filter_by(streamer_id=streamer.id).first():
                continue
            if not is_user_admin and user_follows.count() >= config.streamers_limit_by_user:
                is_limit = True
                break
            session.add(UserFollowing(user_id=user_id, streamer_id=streamer.id))
            added_channels.append(streamer.channel_name)

        session.commit()
        return added_channels, is_limit


def limit_page(page, len_result_list):
    if page > len_result_list:
        page = len_result_list
    if page < 1:
        page = 1
    return page


def create_channel_link(streamer_id, is_online=None, *, label=None):
    login, display = get_channel_names(streamer_id)
    title = f"<b>{get_online(is_online)}{html.quote(label or display)}</b>"
    return f"<a href='https://twitch.tv/{login}'>{title}</a>" if login else title


def create_vod_link(vod_id, user_lang):
    if vod_id is None or str(vod_id) == "-1":
        return user_lang["vod_not_found"]
    return f"<a href='https://twitch.tv/videos/{vod_id}'><b>🔗 {user_lang['link_to_vod']}</b></a>"


def archive_broadcast(session, temp_info, stream):
    viewers_data = temp_info.viewers_data or {}
    session.add(PastBroadcast(
        channel_name=temp_info.user_login or stream.user_login,
        start_time=datetime.fromtimestamp(stream.timestamp_start, tz=pytz.utc),
        end_time=datetime.fromtimestamp(get_timestamp_utc(), tz=pytz.utc),
        is_full=temp_info.is_full,
        stream_id=stream.stream_id,
        user_id=stream.user_id,
        avg_viewers=round(viewers_data.get("avg", 0)),
        max_viewers=viewers_data.get("max", 0),
        title_history=temp_info.title_history or [],
        category_history=temp_info.category_history or [],
    ))


def get_number_of_past_broadcasts(streamer_id):
    with db.get_session() as session:
        return broadcast_history(session, streamer_id).count()


def past_broadcasts_condition(streamer_id):
    return get_number_of_past_broadcasts(streamer_id) > 0


def get_past_broadcasts(streamer_id, index=None):
    with db.get_session() as session:
        broadcasts = broadcast_history(session, streamer_id).order_by(PastBroadcast.start_time, PastBroadcast.id)
        if index is None:
            return broadcasts.all()
        if index >= 0:
            return broadcasts.offset(index).first()
        return None


def get_stream_titles_list(streamer_id, stream_page, titles_page=None):
    stream_info = get_past_broadcasts(streamer_id, stream_page - 1)
    if stream_info is not None and stream_info.title_history:
        titles_list = stream_info.title_history
        if titles_page is not None:
            titles_list = get_page(titles_list, titles_page, config.stream_titles_in_page)
        return titles_list
    return ["No data"]


def get_max_pages_of_stream_titles(streamer_id, stream_page):
    return math.ceil(len(get_stream_titles_list(streamer_id, stream_page)) / config.stream_titles_in_page)


def change_config(key, value):
    if key in CREDENTIAL_ENV_KEYS:
        raise ValueError("Credentials cannot be written to SQLite config")
    session = db.get_session()
    try:
        config_entry = session.query(DBConfig).filter(DBConfig.key == key).first()
        if not config_entry:
            config_entry = DBConfig(key=key, value=value)
            session.add(config_entry)
        else:
            config_entry.value = value
        session.commit()
        config.__init__()
    finally:
        session.close()


def toggle_user_setting(user_id, setting):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            current_value = getattr(user, setting, False)
            setattr(user, setting, not current_value)
            session.commit()
    finally:
        session.close()


def stream_from_twitch(channel_data):
    viewers = channel_data["viewer_count"]
    return StreamObject(
        online=True,
        timestamp_start=round(iso8601.parse_date(channel_data["started_at"]).timestamp()),
        title=html.quote(channel_data["title"]),
        category=html.quote(channel_data["game_name"]) or "Uncategorized",
        viewers_str=format_number(viewers),
        viewers_int=viewers,
        thumbnail_url=channel_data["thumbnail_url"].replace("{width}", "1280").replace("{height}", "720"),
        stream_id=channel_data["id"],
        user_id=channel_data["user_id"],
        user_login=channel_data["user_login"],
    )


def add_last_update(text, user_id, user_lang):
    if text[-1] != "\n":
        text += "\n"

    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        _timezone = user.timezone if user else 0
        text += f"\n{user_lang['last_update']} {timestamp_to_date(get_timestamp_utc(), _timezone)}"
        return text
    finally:
        session.close()
