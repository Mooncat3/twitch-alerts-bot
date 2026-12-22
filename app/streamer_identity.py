"""Persist streamer identities without discarding legacy streamer records."""

from secrets import token_urlsafe

from sqlalchemy import and_, or_

from broadcast_history import group_broadcasts
from models import PastBroadcast, Streamer, UserFollowing
from platforms import KICK, TWITCH, normalize_platform
from streamer_schema import PENDING_STREAMER_PREFIX
from streamer_view import (
    account_identity, apply_streamer_name, current_streamer_groups, notification_groups,
)


def find_streamer_for_login(session, login, platform=TWITCH):
    platform = normalize_platform(platform)
    matches = session.query(Streamer).filter(
        Streamer.platform == platform,
        Streamer.channel_name.collate("NOCASE") == login,
        Streamer.login_current.is_not(False),
    ).order_by(Streamer.id).all()
    known = {streamer.user_id: streamer for streamer in matches if streamer.user_id}
    if len(known) == 1:
        return next(iter(known.values()))
    return next((streamer for streamer in matches if not streamer.user_id), None)


def new_streamer_for_login(login, platform=TWITCH):
    # Keep new subscriptions out of the legacy history backfill, even across restarts.
    return Streamer(id=f"{PENDING_STREAMER_PREFIX}{token_urlsafe(12)}", channel_name=login,
                    platform=normalize_platform(platform))


def learn_live_streamer_ids(session, matches):
    """Bind the requested local login only after a matching live stream is returned."""
    for streamer_id, account_id, login in matches:
        streamer = session.get(Streamer, streamer_id)
        if (streamer and not streamer.user_id and streamer.channel_name and account_id
                and streamer.channel_name.lower() == login.lower()):
            streamer.user_id = account_id


def sync_streamer_profiles(session, profiles, platform=TWITCH):
    """Update observed accounts of one platform; a missing profile never rewrites stored data."""
    platform = normalize_platform(platform)
    by_id = {str(account_id): (login, display) for account_id, login, display in profiles
             if account_id and login}
    if not by_id:
        return
    by_login = {login.lower(): account_id for account_id, (login, _) in by_id.items()}
    affected = session.query(Streamer).filter(
        Streamer.platform == platform,
        Streamer.user_id.is_not(None), Streamer.user_id != "",
        or_(Streamer.user_id.in_(tuple(by_id)), Streamer.channel_name.collate("NOCASE").in_(tuple(by_login))),
    )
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


def tracked_streamer_counts(session, user_id=None):
    """Count currently tracked accounts per platform, ignoring former logins and retired aliases."""
    counts = {TWITCH: 0, KICK: 0}
    for group in current_streamer_groups_for_user(session, user_id):
        platform = normalize_platform(getattr(group.profile, "platform", None))
        counts[platform] = counts.get(platform, 0) + 1
    return counts


def unfollow_streamer(session, user_id, streamer_id, platform=None):
    """Remove this chat's follows for one account, matched by id and platform."""
    requested_platform = normalize_platform(platform) if platform is not None else None
    for group in current_streamer_groups_for_user(session, user_id):
        if streamer_id not in group.streamer_ids:
            continue
        group_platform = normalize_platform(getattr(group.profile, "platform", None))
        if requested_platform is not None and group_platform != requested_platform:
            continue
        # Only unfollow rows of this account's platform; never touch a same-named account elsewhere.
        streamer_ids = tuple(
            row_id for (row_id,) in session.query(Streamer.id).filter(
                Streamer.id.in_(group.streamer_ids), Streamer.platform == group_platform,
            )
        )
        if streamer_ids:
            session.query(UserFollowing).filter(
                UserFollowing.user_id == user_id, UserFollowing.streamer_id.in_(streamer_ids),
            ).delete(synchronize_session=False)
            session.commit()
        return True
    return False


def related_streamer_profiles(session, streamers):
    identities = {account_identity(getattr(row, "platform", None), row.user_id) for row in streamers if row.user_id}
    if not identities:
        return []
    account_ids = tuple({account_id for _, account_id in identities})
    platforms = tuple({platform for platform, _ in identities})
    candidates = session.query(Streamer).filter(
        Streamer.user_id.in_(account_ids), Streamer.platform.in_(platforms),
    ).order_by(Streamer.id).all()
    return [row for row in candidates if account_identity(getattr(row, "platform", None), row.user_id) in identities]


def notification_groups_for_user(session, user_id):
    follows = session.query(Streamer, UserFollowing).select_from(Streamer).join(
        UserFollowing, UserFollowing.streamer_id == Streamer.id,
    )
    return notification_groups(follows.filter(UserFollowing.user_id == user_id).order_by(UserFollowing.id))


def history_groups_for_user(session, user_id):
    streamers = followed_streamers(session, user_id)
    identities = sorted({account_identity(getattr(row, "platform", None), row.user_id) for row in streamers if row.user_id})
    if not identities:
        return []
    # Fetch just enough data to group and paginate; load the full row only when opened.
    records = session.query(
        PastBroadcast.id, PastBroadcast.platform, PastBroadcast.user_id, PastBroadcast.channel_name,
        PastBroadcast.display_name, PastBroadcast.stream_id, PastBroadcast.account_history,
    ).filter(or_(*[
        and_(PastBroadcast.platform == platform, PastBroadcast.user_id == account_id)
        for platform, account_id in identities
    ])).order_by(PastBroadcast.start_time, PastBroadcast.id)
    return group_broadcasts(streamers, records, related_profiles=related_streamer_profiles(session, streamers))
