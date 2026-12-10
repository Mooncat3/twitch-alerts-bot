"""Persist Twitch identities without discarding legacy streamer records."""

from secrets import token_urlsafe

from sqlalchemy import or_

from broadcast_history import group_broadcasts
from models import PastBroadcast, Streamer, UserFollowing
from streamer_schema import PENDING_STREAMER_PREFIX
from streamer_view import apply_streamer_name, current_streamer_groups, notification_groups


def find_streamer_for_login(session, login):
    matches = session.query(Streamer).filter(
        Streamer.channel_name.collate("NOCASE") == login,
        Streamer.login_current.is_not(False),
    ).order_by(Streamer.id).all()
    known = {streamer.user_id: streamer for streamer in matches if streamer.user_id}
    if len(known) == 1:
        return next(iter(known.values()))
    return next((streamer for streamer in matches if not streamer.user_id), None)


def new_streamer_for_login(login):
    # Keep new subscriptions out of the legacy history backfill, even across restarts.
    return Streamer(id=f"{PENDING_STREAMER_PREFIX}{token_urlsafe(12)}", channel_name=login)


def learn_live_streamer_ids(session, matches):
    """Bind the requested local login only after a matching live stream is returned."""
    for streamer_id, twitch_id, login in matches:
        streamer = session.get(Streamer, streamer_id)
        if (streamer and not streamer.user_id and streamer.channel_name and twitch_id
                and streamer.channel_name.lower() == login.lower()):
            streamer.user_id = twitch_id


def sync_streamer_profiles(session, profiles):
    """Update observed accounts only; a missing profile never rewrites stored data."""
    by_id = {twitch_id: (login, display) for twitch_id, login, display in profiles if twitch_id and login}
    if not by_id:
        return
    by_login = {login.lower(): twitch_id for twitch_id, (login, _) in by_id.items()}
    affected = session.query(Streamer).filter(Streamer.user_id.is_not(None), Streamer.user_id != "", or_(
        Streamer.user_id.in_(tuple(by_id)), Streamer.channel_name.collate("NOCASE").in_(tuple(by_login)),
    ))
    for streamer in affected:
        if streamer.user_id in by_id:
            login, display = by_id[streamer.user_id]
            apply_streamer_name(streamer, login, display)
            streamer.login_current = by_login[login.lower()] == streamer.user_id
        else:
            # Retain the name on its old record, but don't link to another account.
            streamer.login_current = False


def followed_streamers(session, user_id=None):
    query = session.query(Streamer).join(UserFollowing, UserFollowing.streamer_id == Streamer.id)
    if user_id is not None:
        query = query.filter(UserFollowing.user_id == user_id)
    return query.distinct().all()


def current_streamer_groups_for_user(session, user_id=None):
    followed = followed_streamers(session, user_id)
    if not followed:
        return []
    known = session.query(Streamer).filter(Streamer.user_id.is_not(None), Streamer.user_id != "").all()
    return current_streamer_groups(followed, known)


def related_streamer_profiles(session, streamers):
    twitch_ids = {streamer.user_id for streamer in streamers if streamer.user_id}
    if not twitch_ids:
        return []
    return session.query(Streamer).filter(Streamer.user_id.in_(tuple(twitch_ids))).order_by(Streamer.id).all()


def notification_groups_for_user(session, user_id):
    follows = session.query(Streamer, UserFollowing).select_from(Streamer).join(
        UserFollowing, UserFollowing.streamer_id == Streamer.id,
    )
    return notification_groups(follows.filter(UserFollowing.user_id == user_id).order_by(UserFollowing.id))


def history_groups_for_user(session, user_id):
    streamers = followed_streamers(session, user_id)
    twitch_ids = {streamer.user_id for streamer in streamers if streamer.user_id}
    if not twitch_ids:
        return []
    # Fetch just enough data to group and paginate; load the full row only when opened.
    records = session.query(
        PastBroadcast.id, PastBroadcast.user_id, PastBroadcast.channel_name, PastBroadcast.display_name,
        PastBroadcast.stream_id, PastBroadcast.account_history,
    ).filter(PastBroadcast.user_id.in_(tuple(twitch_ids))).order_by(PastBroadcast.start_time, PastBroadcast.id)
    return group_broadcasts(streamers, records, related_profiles=related_streamer_profiles(session, streamers))
