"""Lightweight in-process rate limiting for auth endpoints.

Counters live in Django's default local-memory cache. That is coherent here
only because the deployment runs exactly one worker process (the single-runner
invariant — see CLAUDE.md and entrypoint.sh). Scaling out to multiple workers
would require a shared cache backend (e.g. Redis) before these limits remain
meaningful; until then per-process counting is correct.

The counter uses a fixed window: the first failure seeds the count with a TTL,
later failures increment it without extending the window, and the key expires
on its own. ``cache.add`` followed by ``cache.incr`` is not a single atomic
operation, so under concurrent requests the running total may be off by one;
that is acceptable for a throttle (it never under-counts to zero) and avoids
introducing a lock on the request path.
"""
from django.conf import settings
from django.core.cache import cache


def client_ip(request) -> str:
    """Client IP for keying rate limits.

    A client can send any ``X-Forwarded-For`` header, so its leftmost entries
    cannot be trusted. Each proxy in front of the app (Caddy or Traefik)
    adds the address it received the request from on the right. So the
    client is the entry ``PRESENCE_TRUSTED_PROXIES`` places from the right.

    ``REMOTE_ADDR`` is used when there is no proxy (0), and when the header
    has fewer entries than there are proxies: then the request did not pass
    through all of them, and no entry can be trusted. A constant is used when
    neither is present, so the limiter still groups such callers together.
    """
    remote_addr = request.META.get("REMOTE_ADDR", "") or "unknown"
    proxies = settings.PRESENCE_TRUSTED_PROXIES
    if proxies == 0:
        return remote_addr
    header = request.headers.get("X-Forwarded-For", "")
    entries = [entry.strip() for entry in header.split(",") if entry.strip()]
    if len(entries) < proxies:
        return remote_addr
    return entries[-proxies]


def _cache_key(scope: str, subject: str) -> str:
    return f"ratelimit:{scope}:{subject}"


def is_blocked(scope: str, subject: str, *, limit: int) -> bool:
    """True once recorded failures for (scope, subject) have reached ``limit``."""
    return cache.get(_cache_key(scope, subject), 0) >= limit


def record_failure(scope: str, subject: str, *, window_seconds: int) -> int:
    """Count one failure in the current window; return the running total."""
    key = _cache_key(scope, subject)
    if cache.add(key, 1, timeout=window_seconds):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        # The key expired between the add and the incr; reseed the window.
        cache.set(key, 1, timeout=window_seconds)
        return 1


def clear(scope: str, subject: str) -> None:
    """Drop the failure counter, e.g. after a successful authentication."""
    cache.delete(_cache_key(scope, subject))
