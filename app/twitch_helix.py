"""Batch the Helix identity and live stream lookups at Twitch's 100-item limit."""


async def _fetch_batches(request, url, parameter, values, *, live=False):
    values = list(dict.fromkeys(values))
    results = []
    for start in range(0, len(values), 100):
        batch = values[start:start + 100]
        params = {parameter: batch}
        if live:
            params.update(first=len(batch), type="live")
        results.extend(await request(url, params))
    return results


async def fetch_live_streams(request, url, user_ids):
    return await _fetch_batches(request, url, "user_id", user_ids, live=True)


async def fetch_live_streams_by_login(request, url, logins):
    return await _fetch_batches(request, url, "user_login", logins, live=True)


async def fetch_users_by_id(request, url, user_ids):
    return await _fetch_batches(request, url, "id", user_ids)
