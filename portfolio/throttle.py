"""Fixed-window rate limiting backed by Django's cache.

Why this exists
---------------
The dashboard login used to accept unlimited password attempts. Against a
single admin account that *is* the whole attack surface: an attacker only
needs to get lucky once, and a weak or breached-site password falls in
minutes. The public contact form has the same problem from the other side --
every rejected attempt still burns a message slot out of the Web3Forms
monthly quota, so a script scraping the endpoint can drain it for free.

Both are solved the same way: count attempts per key inside a fixed time
window and refuse to process once the budget is spent.

Design notes
------------
* ``django.core.cache`` rather than the database or the session. The cache
  is already configured and, crucially, lives *outside* the auth path, so a
  flood cannot load the database or the Mongo connection.
* Fixed windows are self-expiring: when the clock rolls over, the old key is
  never read again, so nothing needs to clean it up.
* The counter is NOT reset on a successful login by itself -- only explicitly
  (see ``reset``). Auto-resetting would let an attacker who knows one valid
  password keep probing for others forever.
* Fail-open. Rate limiting is a mitigation, not a correctness requirement;
  a broken cache must never lock the owner out of their own dashboard.
"""

import time

from django.conf import settings
from django.core.cache import cache


def client_ip(request):
    """Best-effort client address, or ``None`` if it cannot be trusted.

    Used as a throttle key. Two failure modes matter:

    1. Render terminates TLS in front of the app, so ``REMOTE_ADDR`` is
       always the proxy and identical for every visitor -- useless as a key.
       Render populates ``X-Forwarded-For`` with the real client, so prefer
       its first entry.
    2. If that header is ever absent *while* behind the proxy, there is no
       per-client value to key on. Returning the shared proxy address would
       put every visitor in one bucket, so the fifth message from anyone
       would lock out everybody. That is far worse than going unthrottled,
       so ``None`` is returned and the caller skips IP-based limiting.

    The header is client-controlled and therefore spoofable, which is why the
    login throttle *also* keys on the username: rotating the header defeats
    the per-IP counter but can never defeat the per-account one, and the
    per-account counter is what actually protects the password.
    """
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        candidate = forwarded.split(',')[0].strip()
        if candidate:
            return candidate

    remote = request.META.get('REMOTE_ADDR', '')
    if settings.IS_BEHIND_PROXY:
        # Behind a proxy, REMOTE_ADDR is the proxy itself -- shared by
        # everyone, so it must not be used as a throttle key.
        return None
    return remote or 'unknown'


class RateLimitExceeded(Exception):
    """A key has exhausted its attempt budget for the current window."""

    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))
        super().__init__(f"rate limited, retry in {self.retry_after}s")


def _key(kind, ident, window, now):
    """Cache key for the window ``now`` falls into.

    The window index is part of the key, which is what makes this
    self-expiring: a stale index is simply never looked up again.
    """
    return f"rl:{kind}:{int(now // window)}:{ident}"


def attempt(kind, ident, limit, window):
    """Record one attempt.

    Returns the number of attempts still available, or raises
    :class:`RateLimitExceeded` once ``limit`` has been passed. ``retry_after``
    is the seconds remaining in the current window, so the view can show an
    honest "try again in Ns" instead of pretending the password was wrong.
    """
    now = time.time()
    key = _key(kind, ident, window, now)
    try:
        count = int(cache.get(key, 0) or 0) + 1
        # Full window (not "remaining") so a key written late in the window
        # still outlives it -- at worst it lingers one extra window.
        cache.set(key, count, timeout=window * 2)
    except Exception:
        return limit - 1  # cache unavailable: fail open

    if count > limit:
        elapsed = now - (int(now // window) * window)
        raise RateLimitExceeded(window - elapsed)
    return limit - count


def reset(kind, ident, window):
    """Forget a key's attempts.

    Called after a *successful* login so a real user who fat-fingered their
    password three times is not locked out for the rest of the window.
    """
    try:
        cache.delete(_key(kind, ident, window, time.time()))
    except Exception:
        pass


def configured(kind, default_limit, default_window):
    """Resolve ``<KIND>_RATE_LIMIT`` / ``<KIND>_RATE_WINDOW`` from settings.

    Reading them per call (rather than at import) means tests and the owner
    can tune a limit without restarting anything.
    """
    limit = int(getattr(settings, f'{kind.upper()}_RATE_LIMIT', default_limit))
    window = int(getattr(settings, f'{kind.upper()}_RATE_WINDOW', default_window))
    return limit, window
