import socket
from functools import partial
from math import ceil
from typing import Any
from uuid import uuid4
from aiogram.client.session.aiohttp import AiohttpSession
from functions import *
from contextlib import suppress
import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters.command import Command
from telegram_bot_pagination import InlineKeyboardPaginator
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter, \
    TelegramServerError, TelegramMigrateToChat
from aiohttp.client_exceptions import ClientConnectorError, ClientOSError, InvalidURL
import signal
from models import *
import asyncio
from bot_credentials import CredentialsError
from streamer_identity import learn_live_streamer_ids, sync_streamer_profiles, tracked_streamer_counts, unfollow_streamer
from streamer_view import format_tracked_channels
from twitch_helix import fetch_live_streams, fetch_live_streams_by_login, fetch_users_by_id
from platforms import (
    KICK, TWITCH, filter_channel_logins, live_to_stream_object, platform_badge, platform_profile_url,
    preview_needs_cache_bust, streamer_platform,
)
from kick_api import KickRequestError
from platform_providers import KickProvider, TwitchProvider
from vod_lookup import (
    can_search_vod, fetch_kick_videos, fetch_twitch_videos, find_kick_vod, find_twitch_vod, kick_vod_slugs,
)

class IPv4OnlyAiohttpSession(AiohttpSession):
    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self._connector_init["family"] = socket.AF_INET

bot_session = IPv4OnlyAiohttpSession()

bot_props = DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True)
bot = Bot(token=config.bot_token, default=bot_props, session=bot_session)
dp = Dispatcher()

all_exceptions = (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter,
                  TelegramServerError, ClientConnectorError, ClientOSError, asyncio.TimeoutError, InvalidURL,
                  TelegramMigrateToChat)
                  
exception_texts_for_del_user = ["bot was blocked", "chat not found"]


PROFILE_REFRESH_INTERVAL = 300  # Also reconcile logins for accounts that are offline.


class TwitchRequestError(Exception):
    pass


PlatformRequestError = (TwitchRequestError, KickRequestError)


async def request_helix(session, url, params):
    try:
        for can_refresh in (True, False):
            async with session.get(url, params=params) as response:
                if response.status == 200:
                    payload = await response.json(loads=deserialize_func)
                    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                        raise TwitchRequestError("Twitch returned an invalid response")
                    return payload["data"]
                if response.status != 401:
                    raise TwitchRequestError(f"Twitch returned HTTP {response.status}")
            if not can_refresh or not await update_oauth_token(session):
                raise TwitchRequestError("Twitch authorization failed after attempting token refresh")
            session.headers.update(config.head)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        raise TwitchRequestError("Twitch request failed") from None


async def refresh_platform_profiles(provider, groups):
    platform = provider.platform
    accounts = {group.profile.user_id for group in groups
                if group.profile.user_id and streamer_platform(group.profile) == platform}
    if not accounts:
        return
    profiles = await provider.fetch_profiles(sorted(accounts))
    if profiles:
        with db.get_session() as session:
            sync_streamer_profiles(session, profiles, platform=platform)
            session.commit()


async def fetch_platform_snapshot(provider, groups, previous_streams):
    platform = provider.platform
    platform_groups = [group for group in groups if streamer_platform(group.profile) == platform]
    by_id = {group.profile.user_id: group for group in platform_groups if group.profile.user_id}
    # Only logins that can be sent to this platform are looked up by name.
    by_login = {group.profile.channel_name.lower(): group for group in platform_groups
                if not group.profile.user_id and group.profile.channel_name}
    by_login = {login: by_login[login]
                for login in filter_channel_logins(by_login, config.user_pattern(platform))}

    live_by_id, live_by_login, profiles = await provider.fetch_live(tuple(by_id), tuple(by_login))
    current = {group.profile.id: StreamObject(user_id=group.profile.user_id or "", platform=platform)
               for group in platform_groups}
    archive_names = {account_identity(streamer_platform(stream), stream.user_id): (stream.user_login, stream.user_display_name)
                     for stream in previous_streams.values() if stream.online and stream.user_id}
    learned_ids, live = [], {}

    def add_live(stream, matched, account_id, login):
        group = by_id.get(account_id, matched)
        _, _, tracking_ids = live.setdefault(account_id, (group, stream, set(group.streamer_ids)))
        tracking_ids.update(matched.streamer_ids)
        if matched.profile.channel_name and matched.profile.channel_name.lower() == login:
            learned_ids.extend((streamer_id, account_id, login) for streamer_id in matched.streamer_ids)
        if not login and group.profile.channel_name:
            stream.user_login = group.profile.channel_name

    for data in live_by_id:
        matched = by_id.get(data.user_id)
        if matched:
            add_live(data, matched, data.user_id, data.user_login)
    for login, data in live_by_login:
        matched = by_login.get((login or data.user_login or "").lower())
        if matched and data.user_id:
            add_live(data, matched, data.user_id, (login or data.user_login or "").lower())
    if platform == KICK:
        # Kick's channel lookup by slug directly identifies the broadcaster, even while offline.
        for account_id, login, _ in profiles:
            matched = by_login.get((login or "").lower())
            if matched:
                learned_ids.extend((streamer_id, account_id, login) for streamer_id in matched.streamer_ids)

    for account_id, (group, stream, tracking_ids) in live.items():
        current.pop(group.profile.id, None)
        stream_platform = streamer_platform(stream)
        stream_obj = live_to_stream_object(stream)
        stream_obj.tracking_streamer_ids = tuple(sorted(tracking_ids))
        saved = archive_names.get(account_identity(stream_platform, account_id))
        if saved:
            saved_login, saved_display = saved
            stream_obj.user_display_name = saved_display or display_name_for_login(
                saved_login, stream_obj.user_login, stream_obj.user_display_name,
            )
            stream_obj.user_login = saved_login
        current[group.profile.id] = stream_obj

    if profiles:
        with db.get_session() as session:
            learn_live_streamer_ids(session, learned_ids)
            sync_streamer_profiles(session, profiles, platform=platform)
            session.commit()
    return current


async def fetch_all_snapshots(providers, groups, previous_streams):
    current, errors = {}, []
    for provider in providers:
        try:
            current.update(await fetch_platform_snapshot(provider, groups, previous_streams))
        except PlatformRequestError as error:
            # One platform's outage must not stop alerts for the other platform.
            errors.append((provider.platform, error))
    if providers and len(errors) == len(providers):
        raise errors[0][1]
    return current, errors


async def get_streams_data(loop):
    connector = aiohttp.TCPConnector(family=socket.AF_INET)
    async with aiohttp.ClientSession(connector=connector) as session:
        request = partial(request_helix, session)
        next_profile_refresh = 0
        kick_provider = KickProvider.create(config, session)
        while True:
            config.update_config()
            session.headers.update(config.head)
            providers = [TwitchProvider(config, request)]
            if config.kick_configured():
                kick_provider._sync_config()
                providers.append(kick_provider)

            groups = get_current_streamer_groups()
            if loop.time() >= next_profile_refresh:
                next_profile_refresh = loop.time() + PROFILE_REFRESH_INTERVAL
                for provider in providers:
                    try:
                        await refresh_platform_profiles(provider, groups)
                    except PlatformRequestError as error:
                        logging.warning("Could not refresh %s profiles: %s", provider.platform, error)

            try:
                current, errors = await fetch_all_snapshots(providers, groups, streams)
            except PlatformRequestError as error:
                logging.warning("Could not fetch live streams: %s", error)
            else:
                for platform, error in errors:
                    logging.warning("Could not fetch %s streams: %s", platform, error)
                streams_past = streams.copy()
                streams.clear()
                streams.update(current)
                changes = check_changes(streams_past)
                update_last_seen_nicknames(streams_past)
                update_category_history(streams_past, changes)
                loop.create_task(send_alerts(changes, loop))

            delete_users_in_queue()
            await send_messages_in_queue()
            loop.create_task(updating_streamer_list(loop))
            await asyncio.sleep(config.update_time)


async def _send_message_to_admins(text):
    for admin_id in config.admins:
        await send(admin_id, text)


def send_message_to_admins(text, error=False):
    if error:
        logging.error(text)
    else:
        logging.info(text)
    loop = asyncio.get_running_loop()
    loop.create_task(_send_message_to_admins(text))


async def update_oauth_token(session):
    async with session.post(config.url_token, data=config.params_to_get_oauth, allow_redirects=False) as response:
        if response.status != 200:
            return False
        try:
            payload = await response.json(loads=deserialize_func)
        except (aiohttp.ContentTypeError, ValueError):
            logging.error("Twitch returned an invalid OAuth response")
            return False

    token = payload.get("access_token") if isinstance(payload, dict) else None
    try:
        config.set_oauth(token)
    except CredentialsError as error:
        logging.error("%s", error)
        return False
    logging.info("Refreshed Twitch OAuth token")
    return True


async def streamers_page(user_id, page, message_id, update_event=True):
    user_lang = get_user_lang(user_id)
    entries = get_main_list_entries(user_id)
    max_pages = number_to_max_page(len(entries))
    page = limit_page(page, max_pages)
    if update_event:
        add_event_to_user(user_id, "in_streamer_list", page, message_id)

    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=page,
        data_pattern="streamers_page|{page}")

    b1 = InlineKeyboardButton(text=f"➕ {user_lang['add_streamers']}", callback_data="add_streamers")
    b2 = InlineKeyboardButton(text=f"❌ {user_lang['delete_streamers']}", callback_data="delete_streamers|1")
    b3 = InlineKeyboardButton(text=f"⚙️ {user_lang['settings']}", callback_data="settings")
    b4 = InlineKeyboardButton(text=f"🔄 {user_lang['refresh']}", callback_data=f"streamers_page|{page}")
    b5 = InlineKeyboardButton(text=f"📚 {user_lang['past_broadcasts_label']}", callback_data="choose_past_broadcast|1")

    paginator.add_after(b4)
    paginator.add_after(b5)
    paginator.add_after(b1, b2)
    paginator.add_after(b3)

    if not entries:
        text = f"{user_lang['empty_list']} {user_lang['please_add_streamers']}"
    else:
        len_list = f"{len(entries)} / {config.streamers_limit_by_user}"
        result_list = create_user_list(user_id, page, entries=entries)
        result = f"{user_lang['show_list_of_streamers'].format(len_list)}\n{''.join(result_list)}"
        text = add_last_update(result, user_id, user_lang)
    return await edit(user_id, text, paginator, message_id=message_id)


async def choose_add_platform(user_id, message_id):
    user_lang = get_user_lang(user_id)
    markup = InlineKeyboardBuilder()
    markup.row(InlineKeyboardButton(
        text=f"{platform_badge(TWITCH)} {user_lang['platform_twitch']}",
        callback_data="add_platform|twitch",
    ))
    markup.row(InlineKeyboardButton(
        text=f"{platform_badge(KICK)} {user_lang['platform_kick']}",
        callback_data="add_platform|kick",
    ))
    markup.row(create_back(user_lang))
    await edit(user_id, user_lang["choose_platform"], markup, message_id=message_id)


async def delete_streamers(user_id, page, message_id):
    user_lang = get_user_lang(user_id)
    groups = get_current_streamer_groups(user_id)
    if not groups:
        await edit(user_id, user_lang["empty_list"], back_markup(user_lang), message_id=message_id)
        return

    max_pages = number_to_max_page(len(groups))
    page = limit_page(page, max_pages)
    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=page,
        data_pattern="delete_streamers|{page}")
    for group in get_page(groups, page):
        profile = group.profile
        paginator.add_before(InlineKeyboardButton(
            text=f"❌ {streamer_label(profile, badge=True)}",
            callback_data=f"delete|{profile.id}|{streamer_platform(profile)}|{page}",
        ))
    paginator.add_after(create_back(user_lang))
    await edit(user_id, user_lang["delete_nicknames"], paginator, message_id=message_id)


async def edit_alerts(user_id, page, message_id):
    user_lang = get_user_lang(user_id)
    groups = get_notification_groups(user_id)
    if not groups:
        await edit(user_id, f"{user_lang['empty_list']} {user_lang['please_add_streamers']}",
                   back_markup(user_lang), message_id=message_id)
        return

    max_pages = number_to_max_page(len(groups))
    page = limit_page(page, max_pages)
    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=page,
        data_pattern="edit_alerts|{page}")
    for row in create_edit_buttons(groups, page, user_lang):
        paginator.add_before(*row)
    paginator.add_after(create_back(user_lang, settings=True))
    paginator.add_after(create_back(user_lang))
    await edit(user_id, user_lang["edit_alerts"], paginator, message_id=message_id)


async def users_info(user_id, page=1, message_id=None):
    if not is_admin(user_id) or not config.user_info:
        return

    session = db.get_session()
    try:
        total_users = session.query(User).count()
        page = limit_page(page, total_users)
        current_user = session.query(User).order_by(User.reg_date).offset(page - 1).limit(1).first()
        if not current_user:
            return
        user_info = create_user_info(current_user.id, admin_id=user_id)
        paginator = InlineKeyboardPaginator(
            page_count=total_users,
            current_page=page,
            data_pattern="users_info|{page}"
        )
        await edit(user_id, user_info, paginator, is_bold=False, message_id=message_id)
    finally:
        session.close()


async def open_settings(user_id, message_id):
    user_lang = get_user_lang(user_id)
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return

        time_range = change_timezone(user.time_range, user.timezone, back=True)
        if time_range == "00:00-23:59":
            time_range = user_lang["time_always"]
        is_turned_b3 = get_state(user.mute_alerts)
        is_turned_b5 = get_state(user.is_show_category)

        b1 = InlineKeyboardButton(text=user_lang["change_lang"], callback_data="change_language")
        b2 = InlineKeyboardButton(text=f"{user_lang['choose_time']} {time_range}", callback_data="change_time")
        b3 = InlineKeyboardButton(text=f"{is_turned_b3} {user_lang['mute_alerts']}", callback_data="mute_alerts_change")
        b4 = InlineKeyboardButton(text=user_lang["edit_alerts"], callback_data="edit_alerts|1")
        b5 = InlineKeyboardButton(text=f"{is_turned_b5} {user_lang['show_category_button']}",
                                  callback_data="show_category")

        markup = InlineKeyboardBuilder()
        for elem in [b5, b3, b2, b4, b1]:
            markup.row(elem)
        markup.row(create_back(user_lang))
        await edit(user_id, f"⚙️ {user_lang['settings']}", markup, message_id=message_id)
    finally:
        session.close()


async def process_delete_commands(user_id, command, args, message_id):
    page = int(args[-1])
    if command == "delete":
        # Buttons created before the platform argument existed only carry the id and page.
        platform = args[1] if len(args) > 2 else None
        with db.get_session() as session:
            unfollow_streamer(session, user_id, args[0], platform)
    await delete_streamers(user_id, page, message_id)


async def edit_alert(user_id, streamer_id, index, page, message_id):
    with db.get_session() as session:
        for group in notification_groups_for_user(session, user_id):
            if any(follow.streamer_id == streamer_id for follow in group.follows):
                if group.toggle(index, len(bin_to_list(group.alert_settings))):
                    session.commit()
                break
    await edit_alerts(user_id, page, message_id)


async def process_command(command, args, user_id, message_id):
    reset_user_events(user_id, message_id)
    user_lang = get_user_lang(user_id)

    match command:
        case "start":
            session = db.get_session()
            try:
                user = session.query(User).filter(User.id == user_id).first()
                if user:
                    user.lang = args[0]
                    session.commit()
            finally:
                session.close()
            await process_command("menu", [], user_id, message_id)

        case "settings":
            await open_settings(user_id, message_id)

        case "menu":
            await menu(user_id, message_id)

        case "change_language":
            await start(user_id, message_id)

        case "change_time":
            add_event_to_user(user_id, "in_change_time", message_id, message_id)
            await edit(user_id, user_lang["enter_date"], back_markup(user_lang, add_settings=True),
                       message_id=message_id)

        case "mute_alerts_change":
            toggle_user_setting(user_id, "mute_alerts")
            await process_command("settings", [], user_id, message_id)

        case "show_category":
            toggle_user_setting(user_id, "is_show_category")
            await process_command("settings", [], user_id, message_id)

        case "add_streamers":
            await choose_add_platform(user_id, message_id)

        case "add_platform":
            platform = normalize_platform(args[0])
            interaction = f"{uuid4().hex}:{platform}"
            add_event_to_user(user_id, "in_add_streamers", arg=interaction, message_id=message_id)
            text = user_lang[f"enter_nicknames_{platform}"]
            await edit(user_id, f"{platform_badge(platform)} {text}", back_markup(user_lang), message_id=message_id)

        case "delete_streamers" | "delete":
            await process_delete_commands(user_id, command, args, message_id)

        case "edit_alert":
            await edit_alert(user_id, args[0], int(args[1]), int(args[2]), message_id)

        case "edit_alerts":
            await edit_alerts(user_id, int(args[0]), message_id)

        case "users_info":
            await users_info(user_id, int(args[0]), message_id)

        case "streamers_page":
            await streamers_page(user_id, int(args[0]), message_id)

        case "choose_past_broadcast":
            await choose_past_broadcast(user_id, int(args[0]), message_id)

        case "past_broadcasts":
            await open_past_broadcasts(user_id, args[0], int(args[1]), int(args[2]), message_id)

        case "search_vod":
            await process_search_vod(user_id, args[0], int(args[1]), int(args[2]), message_id)

        case "stream_titles":
            await stream_titles(user_id, args[0], int(args[1]), int(args[2]), int(args[3]), message_id)


async def stream_titles(user_id, history_key, main_page, stream_page, titles_page, message_id):
    group = get_broadcast_group(user_id, history_key)
    stream_info = get_past_broadcast(group, stream_page)
    if stream_info is None:
        return await choose_past_broadcast(user_id, main_page, message_id)

    user_lang = get_user_lang(user_id)
    titles = stream_info.title_history or ["No data"]
    max_pages = ceil(len(titles) / config.stream_titles_in_page)
    titles_page = limit_page(titles_page, max_pages)
    title_history = "\n\n".join(get_page(titles, titles_page, config.stream_titles_in_page))

    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=titles_page,
        data_pattern=f"stream_titles|{history_key}|{main_page}|{stream_page}|" + "{page}")
    paginator.add_after(InlineKeyboardButton(text=f"⬅️ {user_lang['return_to_list']}",
                                             callback_data=f"past_broadcasts|{history_key}|{main_page}|{stream_page}"))
    paginator.add_after(create_back(user_lang))

    await edit(user_id, title_history, paginator, message_id=message_id)


async def process_search_vod(user_id, history_key, main_page, stream_page, message_id):
    group = get_broadcast_group(user_id, history_key)
    stream_info = get_past_broadcast(group, stream_page)
    if stream_info is not None:
        login, previous_logins = vod_channel_info(group, stream_info)
        await search_vod(stream_info, current_login=login, previous_logins=previous_logins)
    await open_past_broadcasts(user_id, history_key, main_page, stream_page, message_id)


def vod_channel_info(group, stream_info):
    """(login, previous_logins) for building/querying a VOD link, falling back to the recorded name."""
    login, previous_logins = None, ()
    if group is not None:
        with db.get_session() as session:
            streamer = session.get(Streamer, group.streamer_id)
            if streamer is not None:
                login = streamer.channel_name if streamer.login_current is not False else None
                previous_logins = tuple(streamer.previous_logins or ())
    return login or stream_info.channel_name, previous_logins


async def choose_past_broadcast(user_id, page, message_id):
    user_lang = get_user_lang(user_id)
    groups = get_broadcast_groups(user_id)
    if not groups:
        await edit(user_id, user_lang["empty_list"], back_markup(user_lang), message_id=message_id)
        return

    max_pages = number_to_max_page(len(groups))
    page = limit_page(page, max_pages)
    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=page,
        data_pattern="choose_past_broadcast|{page}")
    for element in create_past_broadcasts_list(groups, page):
        paginator.add_before(element)
    paginator.add_after(create_back(user_lang))

    await edit(user_id, user_lang["past_broadcasts_select"], paginator, message_id=message_id)


async def open_past_broadcasts(user_id, history_key, main_page, stream_page, message_id):
    group = get_broadcast_group(user_id, history_key)
    if group is None:
        return await choose_past_broadcast(user_id, main_page, message_id)
    max_pages = len(group.broadcast_ids)
    stream_page = limit_page(stream_page, max_pages)
    stream_info = get_past_broadcast(group, stream_page)
    if stream_info is None:
        return await choose_past_broadcast(user_id, main_page, message_id)

    user_lang = get_user_lang(user_id)
    paginator = InlineKeyboardPaginator(
        page_count=max_pages,
        current_page=stream_page,
        data_pattern=f"past_broadcasts|{history_key}|{main_page}|" + "{page}")
    if stream_info.title_history:
        paginator.add_before(InlineKeyboardButton(text=f"📜 {user_lang['title_history']}",
                                                  callback_data=f"stream_titles|{history_key}|{main_page}|{stream_page}|1"))
    paginator.add_after(InlineKeyboardButton(text=f"⬅️ {user_lang['return_to_list']}",
                                             callback_data=f"choose_past_broadcast|{main_page}"))
    paginator.add_after(create_back(user_lang))

    with db.get_session() as session:
        user = session.get(User, user_id)
        user_tz = user.timezone if user else 0
    start_time, end_time = (stream_info.start_time.replace(tzinfo=pytz.utc).timestamp(),
                            stream_info.end_time.replace(tzinfo=pytz.utc).timestamp())
    category_history = parse_category_history(group.streamer_id, stream_info, start_time, end_time)
    text = user_lang["past_broadcast_card"].format(
        create_channel_link(group.streamer_id, label=group.label_for_broadcast(stream_info),
                            platform=group.platform),
        timestamp_to_date(start_time, user_tz),
        timestamp_to_date(end_time, user_tz),
        format_h_m_s(end_time - start_time),
        format_number(stream_info.avg_viewers),
        format_number(stream_info.max_viewers),
        category_history,
    )
    platform = get_broadcast_platform(group)
    channel_login, _ = vod_channel_info(group, stream_info)
    if stream_info.vod_id:
        text += f"\n\n{create_vod_link(stream_info.vod_id, user_lang, platform=platform, channel=channel_login)}"
    elif can_search_vod(platform, stream_info, channel_login):
        paginator.add_before(InlineKeyboardButton(text=f"🔍 {user_lang['search_vod']}",
                                                  callback_data=f"search_vod|{history_key}|{main_page}|{stream_page}"))
    await edit(user_id, text, paginator, message_id=message_id, is_bold=False)


async def search_vod(stream_info, current_login=None, previous_logins=()):
    if not stream_info.vod_id:
        platform = streamer_platform(stream_info)
        result = None
        try:
            connector = aiohttp.TCPConnector(family=socket.AF_INET)
            async with aiohttp.ClientSession(connector=connector) as session:
                if platform == KICK:
                    for slug in kick_vod_slugs(stream_info.channel_name, current_login, previous_logins):
                        entries = await fetch_kick_videos(session, config.url_kick_videos, slug,
                                                          loads=deserialize_func)
                        if entries is not None:
                            result = find_kick_vod(entries, stream_id=stream_info.stream_id,
                                                   start_time=stream_info.start_time)
                            if result:
                                break
                else:
                    session.headers.update(config.head)
                    records = await fetch_twitch_videos(session, config.url_videos, stream_info.user_id,
                                                        loads=deserialize_func)
                    result = find_twitch_vod(records, stream_info.stream_id)
        except (*all_exceptions, ValueError):
            pass

        session = db.get_session()
        try:
            stream_info_db = session.query(PastBroadcast).filter(
                PastBroadcast.id == stream_info.id
            ).first()
            if stream_info_db:
                stream_info_db.vod_id = (result or -1)
                session.commit()
        finally:
            session.close()


async def start(user_id, message_id=None):
    new_user = False
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            new_user = True
            user = User(
                id=user_id,
                following=[],
                reg_date=datetime.now(pytz.utc),
                events=[]
            )
            session.add(user)
            session.commit()
    finally:
        session.close()

    choose_language_list = []
    markup = InlineKeyboardBuilder()
    for lang_code, lang in config.language.items():
        flag = lang["flag"]
        choose_language_list.append(f"{flag} {lang['choose_language']}")
        markup.row(InlineKeyboardButton(text=f"{flag} {lang['name']}", callback_data=f"start|{lang_code}"))

    message_id_edit = await edit(user_id, " | ".join(choose_language_list), markup, message_id=message_id)
    if message_id is None:
        get_user_events(user_id).clear()
        await update_menu_id(user_id, message_id_edit)
    return new_user


async def menu(user_id, message_id=None):
    if user_id in [u.id for u in db.get_session().query(User).all()]:
        message_id_edit = await streamers_page(user_id, 1, message_id)
        if message_id is None:
            await update_menu_id(user_id, message_id_edit)


@dp.callback_query(lambda call: True)
async def process_callback(callback):
    message = callback.message
    user_id = str(message.chat.id)

    with suppress(*all_exceptions):
        await callback.answer()

    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            message_id = int(message.message_id)
            args = callback.data.split("|")
            await process_command(args[0], args[1:], user_id, message_id)
    finally:
        session.close()


@dp.message(F.text, Command("start"))
async def start_command(message):
    if config.stop_registration:
        return
    user_id = str(message.chat.id)
    new_user = await start(user_id)
    update_username(message.from_user)
    if new_user:
        send_message_to_admins(f"Registered new user: {get_user_name(user_id)}")


@dp.message(F.text, Command("menu"))
async def menu_command(message):
    user_id = str(message.chat.id)
    await process_command("menu", [], user_id, message_id=None)
    update_username(message.from_user)


@dp.message(F.text, Command("stats"))
async def stats_command(message):
    user_id = str(message.chat.id)
    text = config.logs

    if is_admin(user_id) and text:
        session = db.get_session()
        try:
            admin_tz = session.query(User).filter(User.id == user_id).first().timezone

            user = session.query(User).order_by(User.reg_date.desc()).first()
            d = timestamp_to_date(user.reg_date.replace(tzinfo=pytz.utc).timestamp(),
                                  admin_tz) if user else "N/A"

            total_users = session.query(User).count()
            muted_users = session.query(User).filter(User.mute_alerts).count()
            un_muted_users = session.query(User).filter(~User.mute_alerts).count()

            total_alerts = session.query(Stat.value).filter(Stat.name == "total_alerts").scalar() or 0
            tracked_counts = tracked_streamer_counts(session)

            text = text.format(
                format_tracked_channels(tracked_counts),
                total_users,
                d,
                muted_users,
                un_muted_users,
                total_alerts
            )
            await send(user_id, text)
        finally:
            session.close()


@dp.message(F.text, Command("users"))
async def users_command(message):
    await users_info(str(message.chat.id))


@dp.message(F.text, Command("ban"))
async def ban_command(message):
    user_id = str(message.chat.id)
    args = message.text.split()[1:] if len(message.text.split()) > 1 else None

    if is_admin(user_id) and args:
        user_to_ban = args[0]
        if not is_admin(user_to_ban):
            session = db.get_session()
            try:
                user = session.query(User).filter(User.id == user_to_ban).first()
                if user:
                    users_to_delete_queue.append(user_to_ban)
                    send_message_to_admins(f"Successfully banned {user_to_ban}!")
            finally:
                session.close()


@dp.message(F.text, Command("admin"))
async def admin_command(message):
    user_id = str(message.chat.id)
    args = message.text.split()[1:] if len(message.text.split()) > 1 else None

    if is_admin(user_id) and args and len(args) == 2:
        operation_name, _user_id = args
        session = db.get_session()
        try:
            if operation_name == "add":
                admin = session.query(Admin).filter(Admin.id == _user_id).first()
                if not admin:
                    session.add(Admin(id=_user_id))
                    session.commit()
            elif operation_name == "del":
                admin = session.query(Admin).filter(Admin.id == _user_id).first()
                if admin:
                    session.delete(admin)
                    session.commit()

            config.__init__()
        finally:
            session.close()


@dp.message(F.text)
async def get_text_messages(message):
    user_id = str(message.chat.id)

    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return

        user_lang = get_user_lang(user_id)
        mess = message.text.strip()

        if is_admin(user_id) and mess == "sr":
            change_config("stop_registration", not config.stop_registration)
            await send(user_id, f"Stop registration: {'Yes' if config.stop_registration else 'No'}")
            return

        events = get_user_events(user_id)
        if "in_add_streamers" in events:
            interaction = events["in_add_streamers"]
            platform = normalize_platform(interaction.split(":", 1)[1]) if ":" in interaction else TWITCH
            logins = filter_channels(dict.fromkeys(mess.lower().split()), platform)
            if not logins:
                if platform == KICK:
                    await send(user_id, user_lang["invalid_kick_slug"])
                else:
                    await send(user_id, user_lang["invalid_twitch_login"])
                return
            added_channels, is_limit = add_channels_to_user(user_id, logins, platform)
            if len(added_channels) > 0:
                await send(user_id, f"{user_lang['add_success']} {len(added_channels)} "
                                    f"({html.quote(', '.join(added_channels))})")
            if is_limit:
                await send(user_id, user_lang["limit_streamers"].format(config.streamers_limit_by_user))
            if get_user_events(user_id).get("in_add_streamers") == interaction:
                await process_command("menu", [], user_id, message_id=None)

        elif "in_change_time" in events:
            message_id = events["in_change_time"]

            filter_re = re.fullmatch(config.time_range_pattern, mess)
            if filter_re is None:
                try:
                    timezone_num = int(mess)
                except ValueError:
                    return
                if -12 <= timezone_num <= 14:
                    new_time = change_timezone(user.time_range, timezone_num)
                    user.time_range = new_time
                    user.timezone = timezone_num
                    session.commit()
                    await process_command("settings", [], user_id, message_id)
            else:
                await edit(user_id, user_lang["enter_timezone"], back_markup(user_lang, add_settings=True),
                           message_id=message_id)
                user.time_range = mess
                session.commit()
    finally:
        session.close()


@dp.my_chat_member()
async def delete_user_event(message):
    status = message.new_chat_member.status
    user_id = str(message.chat.id)
    logging.info(f"status {user_id}: {status}")
    if status == "kicked" or status == "left":
        if user_id not in users_to_delete_queue:
            users_to_delete_queue.append(user_id)
    elif status == "member":
        if user_id in users_to_delete_queue:
            users_to_delete_queue.remove(user_id)


async def run_bot():
    while True:
        logging.info("Bot starting...")
        with suppress(*all_exceptions):
            await dp.start_polling(bot, handle_signals=False)
        logging.error(f"Bot shutdown... wait {config.update_time} sec")
        await asyncio.sleep(config.update_time)


async def updating_streamer_list(loop):
    session = db.get_session()
    try:
        users_with_events = session.query(User).join(UserEvent).filter(
            UserEvent.event_type == "in_streamer_list"
        ).all()

        for user in users_with_events:
            event = next((e for e in user.events if e.event_type == "in_streamer_list"), None)
            if event and get_number_of_user_streamers(user.id) > 0:
                loop.create_task(streamers_page(
                    user.id,
                    event.event_data.get("arg", 1),
                    user.menu_id,
                    update_event=False
                ))
    finally:
        session.close()


async def download_stream_preview(url: str, *, platform=None) -> bytes | None:
    timeout = aiohttp.ClientTimeout(total=5)
    # Twitch accepts a cache-buster, but Kick's thumbnail endpoint returns HTTP 400 for unknown query params.
    params = {"t": get_timestamp_utc()} if preview_needs_cache_bust(url, platform) else None
    try:
        connector = aiohttp.TCPConnector(family=socket.AF_INET)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            async with session.get(url, params=params) as response:
                if response.status != 200:
                    logging.warning("Stream preview download returned HTTP %s; sending text only", response.status)
                    return None
                photo = await response.read()
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logging.warning("Stream preview download failed (%s); sending text only", type(exc).__name__)
        return None

    if not photo:
        logging.warning("Stream preview download returned an empty body; sending text only")
        return None
    return photo


async def send_alerts(changes, loop):
    notified = set()
    for streamer_id, change_data in changes.items():
        stream = streams.get(streamer_id)
        if not stream or not stream.online or not stream.user_id:
            continue
        login, display, profile_platform = get_channel_names(streamer_id)
        platform = streamer_platform(stream)
        if not login:
            # A fresh live response can resolve a pending streamer's ID before the profile sync commits.
            login, display, profile_platform = get_streamer_profile(streamer_id)
        if not login:
            continue
        alerts = []
        with db.get_session() as session:
            followers = session.query(UserFollowing).join(Streamer, Streamer.id == UserFollowing.streamer_id).filter(
                Streamer.user_id == stream.user_id, Streamer.platform == platform,
            )
            recipients = {}
            for following in followers:
                if following.user_id not in recipients:
                    recipients[following.user_id] = [following.user, 0]
                recipients[following.user_id][1] |= alert_mask(following.alert_settings)

            for user_id, (user, settings) in recipients.items():
                notification = user_id, account_identity(platform, stream.user_id)
                if notification in notified:
                    continue
                if user and in_time_range(user.time_range) and not user.mute_alerts:
                    user_lang = get_user_lang(user.id)
                    duration = timestamp_to_duration(stream.timestamp_start)
                    user_bin_list = bin_to_list(settings)
                    viewers_and_duration = f"⌛ {duration}\n👤 {stream.viewers_str}"
                    link_kwargs = {"platform": platform, "login": login if platform == profile_platform else None}

                    answer = ""
                    for change_type in change_data:
                        if change_type == "go_online" and user_bin_list[1]:
                            answer = user_lang["stream_alert"].format(
                                create_channel_link(streamer_id, True, **link_kwargs),
                                stream.title,
                                stream.category
                            )
                        elif change_type == "change_category" and user_bin_list[0]:
                            answer = user_lang["category_alert"].format(
                                create_channel_link(streamer_id, **link_kwargs),
                                stream.category,
                                stream.title,
                                viewers_and_duration
                            )
                        elif change_type == "change_stream_name" and user_bin_list[2]:
                            answer = user_lang["stream_name_alert"].format(
                                create_channel_link(streamer_id, **link_kwargs),
                                stream.title,
                                stream.category,
                                viewers_and_duration
                            )
                        if answer:
                            break

                    if answer:
                        url_button = InlineKeyboardButton(text=user_lang["go_to_stream"],
                                                          url=platform_profile_url(platform, login))
                        alerts.append(AlertObject(user.id, answer, f"{platform_badge(platform)} {display}",
                                                  change_data, url_button))
                        notified.add(notification)

        if alerts:
            loop.create_task(send_alert_batch(alerts, stream.thumbnail_url, platform))


async def send_alert_batch(alerts, thumbnail_url, platform=None):
    photo = await download_stream_preview(thumbnail_url, platform=platform) if thumbnail_url else None
    await asyncio.gather(*(send_alert(alert, photo) for alert in alerts))


async def send_alert(alert, photo):
    markup = InlineKeyboardBuilder([[alert.url_button]]) if alert.url_button is not None else None
    message_id = await send(alert.user_id, alert.text, photo=photo, markup=markup)
    if message_id is not None:
        update_alerts_count(alert.user_id)
        logging.info(f"Send alert to {alert.log_data}")
    else:
        send_message_to_admins(f"Didn't send alert to {alert.log_data}", error=True)


async def shutdown(loop):
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    loop.stop()


async def main():
    loop = asyncio.get_event_loop()

    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, lambda _loop: loop.create_task(shutdown(_loop)), loop)

    get_streams_data_task = loop.create_task(get_streams_data(loop))
    run_bot_task = loop.create_task(run_bot())
    tasks = [get_streams_data_task, run_bot_task]
    with suppress(asyncio.CancelledError):
        await asyncio.gather(*tasks)


async def update_menu_id(user_id, message_id):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if user:
            menu_id = user.menu_id
            user.menu_id = message_id
            session.commit()

            with suppress(*all_exceptions):
                if menu_id is not None:
                    await bot.unpin_chat_message(user_id, menu_id)
                await bot.pin_chat_message(user_id, message_id, disable_notification=True)
    finally:
        session.close()


@dp.message(F.content_type == types.ContentType.MIGRATE_TO_CHAT_ID)
async def migrate_event(message):
    if message.migrate_to_chat_id:
        session = db.get_session()
        try:
            old_id, new_id = str(message.chat.id), str(message.migrate_to_chat_id)
            user = session.query(User).filter(User.id == old_id).first()
            if user:
                user.id = new_id
                session.commit()
        finally:
            session.close()


def delete_users_in_queue():
    if len(users_to_delete_queue) != 0:
        session = db.get_session()
        try:
            for user_id in users_to_delete_queue:
                user = session.query(User).filter(User.id == user_id).first()
                if user:
                    send_message_to_admins(f"Delete user {get_user_name(user_id)}")
                    session.query(UserFollowing).filter(UserFollowing.user_id == user_id).delete()
                    session.query(UserEvent).filter(UserEvent.user_id == user_id).delete()
                    session.delete(user)
            session.commit()
            users_to_delete_queue.clear()
        finally:
            session.close()


async def send_messages_in_queue():
    if len(messages_queue) != 0:
        to_delete = []
        for index, message in enumerate(messages_queue):
            message_id = await process_operation(message)
            if message_id is not None:
                if message.user_id not in config.admins:
                    send_message_to_admins(f"Send message from queue to {message.user_name}")
                to_delete.append(index)
            else:
                logging.error(f"Didn't send message from queue to {message.user_name}")
        delete_several_indexes_from_list(messages_queue, to_delete)


async def process_operation(message):
    session = db.get_session()
    try:
        user = session.query(User).filter(User.id == message.user_id).first()
        if ((user or is_admin(message.user_id)) and
                message.user_id not in users_to_delete_queue):
            markup = message.markup

            if markup is not None:
                if isinstance(markup, InlineKeyboardPaginator):
                    markup = paginator_to_aiogram_markup(markup)
                if hasattr(markup, "as_markup") and callable(getattr(markup, "as_markup")):
                    markup = markup.as_markup()

            text = str(message.text)[:4089]
            text_result = f"<b>{text}</b>" if message.is_bold else text

            try:
                if message.operation == "edit":
                    if message.message_id is not None:
                        await bot.edit_message_text(
                            text_result,
                            message.user_id,
                            message.message_id,
                            reply_markup=markup,
                            **message.kwargs
                        )
                        return message.message_id
                    else:
                        message.operation = "send"

                if message.operation == "send":
                    photo = message.photo
                    if isinstance(photo, str) and photo.startswith(("https://", "http://")):
                        photo = message.photo = await download_stream_preview(photo)
                    if photo:
                        if isinstance(photo, bytes):
                            photo = types.BufferedInputFile(photo, filename="stream-preview.jpg")
                        s = await bot.send_photo(
                            message.user_id,
                            photo,
                            caption=text_result,
                            reply_markup=markup,
                            **message.kwargs
                        )
                    else:
                        s = await bot.send_message(
                            message.user_id,
                            text_result,
                            reply_markup=markup,
                            **message.kwargs
                        )
                    return s.message_id
            except all_exceptions as e:
                if (any((str(e).lower().find(a) != -1 for a in exception_texts_for_del_user)) or
                     isinstance(e, TelegramMigrateToChat)):
                    users_to_delete_queue.append(message.user_id)
                elif message.operation != "edit" and message not in messages_queue:
                    messages_queue.append(message)
                    logging.error(e)
        return None
    finally:
        session.close()


async def edit(user_id, text, markup, is_bold=True, message_id=None, **kwargs):
    message = MessageObject("edit", user_id, text, markup, is_bold, message_id=message_id, kwargs=kwargs)
    return await process_operation(message)


async def send(user_id, text, markup=None, is_bold=False, photo=None, **kwargs):
    message = MessageObject("send", user_id, text, markup, is_bold, photo, kwargs=kwargs)
    return await process_operation(message)


if __name__ == "__main__":
    asyncio.run(main())
