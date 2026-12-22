"""Find archived broadcasts (VODs) on Twitch and Kick.

Twitch exposes archives through Helix /videos. Kick's public API has no VOD endpoint, so Kick VODs
are read from the website's channel videos listing. Each Kick VOD is identified by the UUID stored
in ``video.uuid`` and is watchable at ``https://kick.com/<channel>/videos/<uuid>``.
"""

from datetime import datetime, timezone
from urllib.parse import quote

import iso8601

from platforms import KICK, TWITCH, normalize_platform

# Kick reports the same stream start on both the public API and the website listing, but allow for
# small clock differences between the recorded broadcast and the archived entry.
KICK_START_TOLERANCE = 120


def kick_vod_slugs(channel_name, current_login=None, previous_logins=()):
    """Slugs to query for a Kick broadcast, preferring the streamer's current channel name."""
    slugs = []
    seen = set()
    for slug in (current_login, channel_name, *previous_logins):
        if not isinstance(slug, str):
            continue
        slug = slug.strip()
        if slug and slug.lower() not in seen:
            seen.add(slug.lower())
            slugs.append(slug)
    return slugs


def can_search_vod(platform, stream_info, current_login=None):
    """Whether a VOD lookup button should be offered for a stored broadcast."""
    if normalize_platform(platform) == KICK:
        return bool(getattr(stream_info, "channel_name", None) or current_login)
    return bool(getattr(stream_info, "user_id", None) and getattr(stream_info, "stream_id", None))


def _parse_kick_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = iso8601.parse_date(value.strip())
    except (iso8601.ParseError, ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _as_timestamp(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, str):
        return _parse_kick_time(value)
    return None


def _archived_kick_video(entry):
    """Return (entry, video, uuid) for a public, playable archived Kick video."""
    if not isinstance(entry, dict) or entry.get("is_live"):
        return None
    video = entry.get("video")
    if not isinstance(video, dict):
        return None
    uuid = video.get("uuid")
    if not isinstance(uuid, str) or not uuid.strip():
        return None
    if video.get("is_pruned") or video.get("is_private") or video.get("deleted_at"):
        return None
    status = video.get("status")
    if status is not None and status != "public":
        return None
    return entry, video, uuid.strip()


def _kick_video_ids(entry, video, uuid):
    ids = {uuid}
    for value in (entry.get("id"), video.get("id"), video.get("live_stream_id")):
        if value is not None and str(value) != "":
            ids.add(str(value))
    return ids


def find_kick_vod(entries, *, stream_id=None, start_time=None, tolerance=KICK_START_TOLERANCE):
    """Return the VOD UUID matching a broadcast by stream ID, then by closest start time."""
    if not isinstance(entries, list):
        return None
    videos = [parsed for entry in entries if (parsed := _archived_kick_video(entry))]
    if not videos:
        return None

    if stream_id not in (None, ""):
        stream_id = str(stream_id)
        for entry, video, uuid in videos:
            if stream_id in _kick_video_ids(entry, video, uuid):
                return uuid

    started = _as_timestamp(start_time)
    if started is None:
        return None
    best = None
    for entry, video, uuid in videos:
        entry_start = _parse_kick_time(entry.get("start_time"))
        if entry_start is None:
            continue
        delta = abs(entry_start - started)
        if delta <= tolerance and (best is None or delta < best[0]):
            best = (delta, uuid)
    return best[1] if best else None


def find_twitch_vod(records, stream_id):
    if not stream_id or not isinstance(records, list):
        return None
    for record in records:
        if (isinstance(record, dict) and str(record.get("stream_id")) == str(stream_id)
                and record.get("id") not in (None, "")):
            return str(record["id"])
    return None


async def fetch_kick_videos(session, url_template, slug, *, loads=None):
    """GET the Kick channel videos listing. Returns the list of entries or None on failure."""
    url = url_template.format(slug=quote(slug, safe=""))
    async with session.get(url, headers={"Accept": "application/json"}) as response:
        if response.status != 200:
            return None
        payload = await (response.json(loads=loads) if loads else response.json())
    return payload if isinstance(payload, list) else None


async def fetch_twitch_videos(session, url, user_id, *, loads=None):
    """GET Twitch Helix archive videos for a user. Returns the data list or None on failure."""
    async with session.get(url, params={"type": "archive", "user_id": user_id}) as response:
        if response.status != 200:
            return None
        payload = await (response.json(loads=loads) if loads else response.json())
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, list) else None
