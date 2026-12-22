"""Kick Public API client helpers (OAuth 2.0 Client Credentials / app access token)."""

import asyncio
import logging
import time

import aiohttp
import orjson

CHANNELS_LIMIT = 50
LIVESTREAMS_LIMIT = 100
USERS_LIMIT = 50


class KickRequestError(Exception):
    pass


def _loads(value):
    return orjson.loads(value)


class KickTokenProvider:
    """Caches the app access token obtained from Kick's OAuth token endpoint."""

    def __init__(self, session, token_url, params, *, clock=time.monotonic):
        self.session = session
        self.token_url = token_url
        self.params = params
        self._clock = clock
        self._token = None
        self._expires_at = 0

    def invalidate(self):
        self._token = None
        self._expires_at = 0

    async def get_token(self, *, force_refresh=False):
        if not force_refresh and self._token and self._clock() < self._expires_at:
            return self._token
        if not self.params.get("client_id") or not self.params.get("client_secret"):
            raise KickRequestError("Kick API credentials are not configured")
        try:
            async with self.session.post(self.token_url, data=self.params) as response:
                if response.status != 200:
                    raise KickRequestError(f"Kick token endpoint returned HTTP {response.status}")
                payload = await response.json(loads=_loads)
        except KickRequestError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise KickRequestError("Kick token request failed") from None

        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise KickRequestError("Kick did not return a valid access token")
        expires_in = payload.get("expires_in")
        try:
            lifetime = max(0, int(expires_in))
        except (TypeError, ValueError):
            lifetime = 3600
        self._token = token
        self._expires_at = self._clock() + max(0, lifetime - 60)
        logging.info("Refreshed Kick app access token")
        return token


async def request_kick(session, url, params, tokens):
    try:
        for can_refresh in (True, False):
            token = await tokens.get_token(force_refresh=not can_refresh)
            async with session.get(url, params=params, headers={"Authorization": f"Bearer {token}"}) as response:
                if response.status == 200:
                    payload = await response.json(loads=_loads)
                    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                        raise KickRequestError("Kick returned an invalid response")
                    return payload["data"]
                if response.status != 401:
                    raise KickRequestError(f"Kick returned HTTP {response.status}")
            if not can_refresh:
                raise KickRequestError("Kick authorization failed after attempting token refresh")
            tokens.invalidate()
    except KickRequestError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        raise KickRequestError("Kick request failed") from None


async def _fetch_batches(request, url, parameter, values, *, limit):
    values = list(dict.fromkeys(values))
    results = []
    for start in range(0, len(values), limit):
        results.extend(await request(url, {parameter: values[start:start + limit]}))
    return results


async def fetch_livestreams_by_user_id(request, url, user_ids):
    """GET /public/v1/users/livestreams (up to 100 broadcaster IDs per request)."""
    return await _fetch_batches(request, url, "user_id", user_ids, limit=LIVESTREAMS_LIMIT)


async def fetch_channels_by_slug(request, url, slugs):
    """GET /public/v1/channels by slug (up to 50 slugs, 25 characters each)."""
    slugs = [slug for slug in slugs if slug and len(slug) <= 25]
    return await _fetch_batches(request, url, "slug", slugs, limit=CHANNELS_LIMIT)


async def fetch_channels_by_user_id(request, url, user_ids):
    """GET /public/v1/channels by broadcaster_user_id (up to 50 IDs per request)."""
    return await _fetch_batches(request, url, "broadcaster_user_id", user_ids, limit=CHANNELS_LIMIT)


async def fetch_users_by_id(request, url, user_ids):
    """GET /public/v1/users by user ID (50 IDs per request, matching the channels limit)."""
    return await _fetch_batches(request, url, "id", user_ids, limit=USERS_LIMIT)
