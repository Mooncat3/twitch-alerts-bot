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
from stream_tracking import choose_tracking_snapshot, fill_missing_tracking
from streamer_identity import (
    find_streamer_for_login, followed_streamers, history_groups_for_user, new_streamer_for_login,
    current_streamer_groups_for_user, notification_groups_for_user, related_streamer_profiles,
)
from streamer_view import (
    account_identity, alert_mask, display_name_for_login, main_list_entries, normalize_display_name,
    streamer_account_key, streamer_label,
)
from platforms import (
    KICK, TWITCH, channel_link_html, live_to_stream_object, normalize_platform, parse_twitch_stream, platform_badge,
    streamer_platform, vod_url,
)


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
            login = streamer.channel_name if streamer.user_id and streamer.login_current is not False else None
            return login, streamer_label(streamer), streamer_platform(streamer)
    return None, streamer_id, TWITCH


def get_streamer_profile(streamer_id):
    """Return the current channel profile (login, label, platform) even before its ID is resolved."""
    with db.get_session() as session:
        streamer = session.get(Streamer, streamer_id)
        if streamer:
            login = streamer.channel_name if streamer.login_current is not False else None
            return login, streamer_label(streamer), streamer_platform(streamer)
    return None, streamer_id, TWITCH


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


def get_notification_groups(user_id):
    with db.get_session() as session:
        return notification_groups_for_user(session, user_id)


def create_edit_buttons(groups, page, user_lang):
    cols = user_lang["edit_alerts_text"].split("\n")
    result = [[InlineKeyboardButton(text=col, callback_data="|") for col in ["⠀", *cols]]]
    for group in get_page(groups, page):
        row = [InlineKeyboardButton(text=group.display_label, callback_data="|")]
        for index, value in enumerate(bin_to_list(group.alert_settings)):
            row.append(InlineKeyboardButton(text=get_state(value),
                                            callback_data=f"edit_alert|{group.streamer_id}|{index}|{page}"))
        result.append(row)
    return result


def get_state(value):
    return "✅" if value else "❌"


def bin_to_list(value):
    cols = config.language["en"]["edit_alerts_text"].split("\n")
    bin_value = bin(alert_mask(value))[2:]
    while len(bin_value) < len(cols):
        bin_value = "0" + bin_value
    result = [int(e) for e in bin_value]
    return result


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


def update_last_seen_nicknames(streams_past):
    previous_by_id = previous_states_by_account(streams_past)
    with db.get_session() as session:
        for streamer_id, stream in streams.items():
            previous = (previous_by_id.get(account_identity(streamer_platform(stream), stream.user_id))
                        or streams_past.get(streamer_id))
            if previous and previous.online and not stream.online:
                streamer = session.get(Streamer, streamer_id)
                if streamer:
                    streamer.last_seen = datetime.now(pytz.utc)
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


def get_stream_tracking(session, stream_id, *, streamer_ids=(), started_at=0, platform=TWITCH):
    if not stream_id:
        return None
    snapshots = session.query(TempStreamInfo).filter_by(stream_id=stream_id, platform=platform).all()
    tracking = choose_tracking_snapshot(snapshots, stream_id=stream_id)
    if tracking is None and streamer_ids:
        legacy = session.query(TempStreamInfo).filter(
            TempStreamInfo.platform == platform,
            TempStreamInfo.streamer_id.in_(streamer_ids),
            TempStreamInfo.stream_id.is_(None) | (TempStreamInfo.stream_id == ""),
        ).all()
        tracking = choose_tracking_snapshot(legacy, stream_id=stream_id, started_at=started_at)
    return tracking


def update_category_history(streams_past, changes):
    active = {}
    for streamer_id, stream in streams.items():
        if stream.online and stream.stream_id:
            active.setdefault((streamer_platform(stream), stream.stream_id), []).append((streamer_id, stream))
    followed = {account_identity(streamer_platform(stream), stream.user_id)
                for stream in streams.values() if stream.user_id}
    completed = {key: stream for key, stream in (
        ((streamer_platform(stream), stream.stream_id), stream) for stream in streams_past.values()
        if stream.online and stream.stream_id and account_identity(streamer_platform(stream), stream.user_id) in followed
    ) if key not in active}
    started_keys = {
        (streamer_platform(streams[streamer_id]), streams[streamer_id].stream_id)
        for streamer_id, events in changes.items() if "go_online" in events
    }

    with db.get_session() as session:
        for _key, previous in completed.items():
            temp_info = get_stream_tracking(session, previous.stream_id, platform=streamer_platform(previous))
            if temp_info:
                archive_broadcast(session, temp_info, previous)

        for (platform, stream_id), aliases in active.items():
            streamer_id, stream = aliases[0]
            tracking_ids = {alias_id for alias_id, _ in aliases}
            tracking_ids.update(stream.tracking_streamer_ids)
            temp_info = get_stream_tracking(session, stream_id, streamer_ids=tuple(sorted(tracking_ids)),
                                            started_at=stream.timestamp_start, platform=platform)
            if temp_info is None:
                temp_info = TempStreamInfo(streamer_id=streamer_id, platform=platform)
                session.add(temp_info)
            saw_start = (platform, stream_id) in started_keys
            fill_missing_tracking(temp_info, stream_id=stream_id, user_login=stream.user_login,
                                  display_name=stream.user_display_name, is_full=saw_start)

            categories = temp_info.category_history or []
            timestamp = stream.timestamp_start if saw_start and not categories else get_timestamp_utc()
            if not categories or stream.category not in categories[-1]:
                temp_info.category_history = [*categories, {stream.category: timestamp}]
            titles = temp_info.title_history or []
            if not titles or (stream.title and stream.title != titles[-1]):
                temp_info.title_history = [*titles, stream.title]

            viewers = stream.viewers_int
            stats = temp_info.viewers_data or {}
            count = stats.get("count") or 0
            temp_info.viewers_data = {
                **stats,
                "avg": round(calc_avg(viewers, stats.get("avg") or 0, count), 4),
                "count": count + 1,
                "max": max(viewers, stats.get("max") or 0),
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
    history = data.category_history or []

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
                temp_info = get_stream_tracking(session, stream_data.stream_id,
                                                platform=streamer_platform(stream_data))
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


def get_main_list_entries(user_id):
    with db.get_session() as session:
        followed = followed_streamers(session, user_id)
        return main_list_entries(followed, streams, related_profiles=related_streamer_profiles(session, followed))


def create_user_list(user_id, page=None, *, entries=None):
    if entries is None:
        entries = get_main_list_entries(user_id)

    def list_order(entry):
        state = streams.get(entry.status_id)
        if state and state.online:
            return 0, -state.viewers_int, entry.profile_id
        if state is not None and state.online is False:
            _, seconds = get_delta_last_seen(entry.status_id)
            if seconds is not None:
                return 1, seconds, entry.profile_id
        return 2, 0, entry.profile_id

    result = []
    visible = get_page(sorted(entries, key=list_order), page)
    former_label = get_user_lang(user_id).get("former_streamer_names", "formerly") if any(
        entry.former_names for entry in visible
    ) else ""
    for entry in visible:
        state = streams.get(entry.status_id)
        link = create_channel_link(entry.profile_id, state.online if state is not None else None,
                                   platform=entry.platform)
        former = f" <i>({html.quote(former_label)}: {html.quote(', '.join(entry.former_names))})</i>" if entry.former_names else ""
        result.append(f"\n{link}{former}{create_channel_postfix(entry.status_id, user_id)}")
    return result


def get_broadcast_groups(user_id):
    with db.get_session() as session:
        return history_groups_for_user(session, user_id)


def get_broadcast_group(user_id, key):
    return next((group for group in get_broadcast_groups(user_id) if group.key == key), None)


def create_past_broadcasts_list(groups, page):
    return [InlineKeyboardButton(
        text=f"{group.display_label} ({len(group.broadcast_ids)})",
        callback_data=f"past_broadcasts|{group.key}|{page}|{len(group.broadcast_ids)}",
    ) for group in get_page(groups, page)]


def get_broadcast_platform(group):
    return normalize_platform(getattr(group, "platform", TWITCH))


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


def filter_channels(channels_list, platform=TWITCH):
    pattern = config.user_pattern(platform)
    channels_list_filtered = []
    for chan in channels_list:
        filter_re = re.fullmatch(pattern, chan)
        if filter_re is not None:
            channels_list_filtered.append(filter_re.string)
    return channels_list_filtered


def get_followed_streamers():
    with db.get_session() as session:
        return followed_streamers(session)


def get_current_streamer_groups(user_id=None):
    with db.get_session() as session:
        return current_streamer_groups_for_user(session, user_id)


def create_user_info(user_id, admin_id):
    session = db.get_session()
    try:
        admin_tz = session.query(User).filter(User.id == admin_id).first().timezone

        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return "User not found"

        reg_date = timestamp_to_date(user.reg_date.replace(tzinfo=pytz.utc).timestamp(),
                                     admin_tz) if user.reg_date else "-"

        following_info = [f"{html.quote(group.label)}: {bin_to_list(group.alert_settings)}"
                          for group in notification_groups_for_user(session, user_id)]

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


def previous_states_by_account(streams_past):
    previous = {}
    for stream in streams_past.values():
        key = account_identity(streamer_platform(stream), stream.user_id)
        if stream.user_id and (stream.online or key not in previous):
            previous[key] = stream
    return previous


def check_changes(streams_past):
    changes = {}
    previous_by_id = previous_states_by_account(streams_past)
    for streamer_id, stream in streams.items():
        previous = (previous_by_id.get(account_identity(streamer_platform(stream), stream.user_id))
                    or streams_past.get(streamer_id))
        if previous and stream.online:
            if stream.stream_id != previous.stream_id:
                add_to_changes(changes, streamer_id, "go_online")
            if stream.category != previous.category and previous.category:
                add_to_changes(changes, streamer_id, "change_category")
            if stream.title != previous.title and previous.title:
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


def add_channels_to_user(user_id, logins, platform=TWITCH):
    platform = normalize_platform(platform)
    added_channels = []
    is_limit = False
    with db.get_session() as session:
        if session.get(User, user_id) is None:
            return [], False

        is_user_admin = is_admin(user_id)
        account_keys = {streamer_account_key(streamer) for streamer in followed_streamers(session, user_id)}
        for login in logins:
            streamer = find_streamer_for_login(session, login, platform) or new_streamer_for_login(login, platform)
            key = streamer_account_key(streamer)
            if key in account_keys:
                continue
            if not is_user_admin and len(account_keys) >= config.streamers_limit_by_user:
                is_limit = True
                break
            session.add(streamer)
            session.add(UserFollowing(user_id=user_id, streamer_id=streamer.id))
            account_keys.add(key)
            added_channels.append(f"{platform_badge(platform)} {streamer_label(streamer)}")

        session.commit()
        return added_channels, is_limit


def limit_page(page, len_result_list):
    if page > len_result_list:
        page = len_result_list
    if page < 1:
        page = 1
    return page


def create_channel_link(streamer_id, is_online=None, *, label=None, platform=None, login=None):
    stored_login, display, stored_platform = get_channel_names(streamer_id)
    if login is None:
        login = stored_login or get_streamer_profile(streamer_id)[0]
    if platform is None:
        platform = stored_platform
    platform = normalize_platform(platform)
    return channel_link_html(platform, login, label or display, online_marker=get_online(is_online))


def create_vod_link(vod_id, user_lang, *, platform=TWITCH, channel=None):
    if vod_id is None or str(vod_id) == "-1":
        return user_lang["vod_not_found"]
    url = vod_url(platform, vod_id, channel)
    if url is None:
        return user_lang["vod_not_found"]
    return f"<a href='{url}'><b>🔗 {user_lang['link_to_vod']}</b></a>"


def archive_broadcast(session, temp_info, stream):
    platform = streamer_platform(stream)
    # Different local subscriptions may track the same account's broadcast.
    if session.query(PastBroadcast.id).filter(
        PastBroadcast.platform == platform,
        PastBroadcast.user_id == stream.user_id, PastBroadcast.stream_id == stream.stream_id,
    ).first():
        return
    viewers_data = temp_info.viewers_data or {}
    recorded_login = temp_info.user_login or stream.user_login
    session.add(PastBroadcast(
        platform=platform,
        channel_name=recorded_login,
        display_name=display_name_for_login(recorded_login, temp_info.user_login, temp_info.display_name)
        or display_name_for_login(recorded_login, stream.user_login, stream.user_display_name),
        start_time=datetime.fromtimestamp(stream.timestamp_start, tz=pytz.utc),
        end_time=datetime.fromtimestamp(get_timestamp_utc(), tz=pytz.utc),
        is_full=temp_info.is_full,
        stream_id=stream.stream_id,
        user_id=stream.user_id,
        avg_viewers=round(viewers_data.get("avg", 0)),
        max_viewers=viewers_data.get("max", 0),
        title_history=temp_info.title_history or [],
        category_history=temp_info.category_history or [],
        account_history=True,
    ))


def get_past_broadcast(group, page):
    if group is None or not 1 <= page <= len(group.broadcast_ids):
        return None
    with db.get_session() as session:
        return session.get(PastBroadcast, group.broadcast_ids[page - 1])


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
    return live_to_stream_object(parse_twitch_stream(channel_data))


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
