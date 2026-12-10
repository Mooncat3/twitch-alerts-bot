"""Persist Twitch identities separately from the bot's stable subscription keys."""

from sqlalchemy import or_, select

from models import PastBroadcast, Streamer, UserFollowing
from streamer_schema import merge_streamer_alias


def legacy_login_candidates(session):
    # Startup has already used unambiguous history. Don't guess when a login has conflicting prior IDs.
    recorded_identity = select(PastBroadcast.id).where(
        PastBroadcast.channel_name.collate("NOCASE") == Streamer.channel_name,
        PastBroadcast.user_id.is_not(None), PastBroadcast.user_id != "",
    ).correlate(Streamer).exists()
    return session.query(Streamer).filter(
        Streamer.user_id.is_(None), Streamer.channel_name.is_not(None), ~recorded_identity,
    )


def register_resolved_streamer(session, user):
    """Use a Helix Users result from a login lookup to create or resolve a streamer."""
    twitch_id, login = user["id"], user["login"]
    streamer = session.query(Streamer).filter_by(user_id=twitch_id).one_or_none()
    aliases = legacy_login_candidates(session).filter(
        Streamer.channel_name.collate("NOCASE") == login,
    ).order_by(Streamer.id).all()
    if streamer is None:
        streamer = aliases.pop(0) if aliases else Streamer(id=f"twitch:{twitch_id}")
        session.add(streamer)
    for alias in aliases:
        merge_streamer_alias(session.connection().exec_driver_sql, alias.id, streamer.id)

    streamer.user_id = twitch_id
    sync_streamer_profiles(session, [(twitch_id, login, user["display_name"])])
    return streamer


def sync_streamer_profiles(session, profiles, *, checked_ids=()):
    """Refresh current logins and suppress links that would lead to another account."""
    by_id = {twitch_id: (login, display_name) for twitch_id, login, display_name in profiles}
    by_login = {login.lower(): twitch_id for twitch_id, (login, _) in by_id.items()}
    checked = set(checked_ids).union(by_id)
    if not checked:
        return
    affected = session.query(Streamer).filter(Streamer.user_id.is_not(None), or_(
        Streamer.user_id.in_(checked), Streamer.channel_name.collate("NOCASE").in_(tuple(by_login)),
    ))
    for streamer in affected:
        if streamer.user_id in by_id:
            login, display_name = by_id[streamer.user_id]
            streamer.display_name = display_name
            streamer.channel_name = login if by_login[login.lower()] == streamer.user_id else None
        elif streamer.channel_name:
            streamer.display_name = streamer.display_name or streamer.channel_name
            streamer.channel_name = None


def followed_streamers(session):
    return session.query(Streamer).join(UserFollowing, UserFollowing.streamer_id == Streamer.id).distinct().all()


def broadcast_history(session, streamer_id):
    return session.query(PastBroadcast).join(Streamer, PastBroadcast.user_id == Streamer.user_id).filter(
        Streamer.id == streamer_id,
    )
