"""Daily request caps per anonymous install ID and per IP address.

The extension creates a random install ID (a UUID) on first use and sends it in the
`X-Briefly-Install` header. It identifies an installation, not a person: no account,
email or other personal data is involved.

Counters live in Upstash Redis when it is configured (free tier is plenty), so the caps
hold across Vercel's serverless instances. Without Redis they fall back to process
memory, which only limits each instance separately: fine for local development, weaker
in production.
"""

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)

DAILY_LIMIT_PER_INSTALL = int(os.getenv("DAILY_LIMIT_PER_INSTALL", 100))
DAILY_LIMIT_PER_IP = int(os.getenv("DAILY_LIMIT_PER_IP", 300))

# Upstash's own variable names, or the ones Vercel's Upstash/KV integration creates.
REDIS_URL = (os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL") or "").rstrip("/")
REDIS_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN") or ""

_INSTALL_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_KEY_TTL = 26 * 3600  # a little over a day, so a counter outlives its UTC date

_memory = {}
_memory_lock = threading.Lock()


def valid_install_id(value):
    value = (value or "").strip().lower()
    return value if _INSTALL_ID.match(value) else None


def _today():
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def _incr_redis(key):
    res = requests.post(
        f"{REDIS_URL}/pipeline",
        headers={"Authorization": f"Bearer {REDIS_TOKEN}"},
        json=[["INCR", key], ["EXPIRE", key, _KEY_TTL]],
        timeout=3,
    )
    res.raise_for_status()
    return int(res.json()[0]["result"])


def _incr_memory(key):
    now = time.time()
    with _memory_lock:
        if len(_memory) > 50_000:  # drop expired counters now and then
            for k in [k for k, (_, exp) in _memory.items() if exp < now]:
                del _memory[k]
        count, exp = _memory.get(key, (0, now + _KEY_TTL))
        _memory[key] = (count + 1, exp)
        return count + 1


def _incr(key):
    if REDIS_URL and REDIS_TOKEN:
        try:
            return _incr_redis(key)
        except Exception as exc:  # noqa: BLE001 - never block users because the counter store is down
            log.warning("Quota store unavailable, using memory: %s", exc)
    return _incr_memory(key)


def check_daily_quota(install_id, ip):
    """Count this request. Returns None if allowed, or a user-facing message if over a cap.

    Requests without a valid install ID (old extension versions, scripts) are capped per IP
    at the install limit, so leaving the header out doesn't buy more requests.
    """
    day = _today()
    subject = f"install:{install_id}" if install_id else f"noid:{ip}"
    if DAILY_LIMIT_PER_INSTALL > 0 and _incr(f"briefly:quota:{day}:{subject}") > DAILY_LIMIT_PER_INSTALL:
        return (
            f"You've used today's {DAILY_LIMIT_PER_INSTALL} free cloud summaries. "
            "The limit resets at midnight UTC."
        )
    # A looser cap per network, so generating fresh install IDs doesn't get around the limit.
    if DAILY_LIMIT_PER_IP > 0 and _incr(f"briefly:quota:{day}:ip:{ip}") > DAILY_LIMIT_PER_IP:
        return "Your network has used today's free cloud summaries. The limit resets at midnight UTC."
    return None
