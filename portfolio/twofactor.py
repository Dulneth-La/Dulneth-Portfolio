"""TOTP second factor: code verification, QR rendering, backup codes.

Why a hand-rolled module instead of django-otp
----------------------------------------------
django-otp is the usual answer, but it wants middleware, a device model and a
``otp_device`` session key threaded through the login flow. That is a lot of
moving parts for one account on one dashboard, and every one of them is
something that has to be re-audited when the session or the auth flow changes.
Everything here is a few lines of ``pyotp`` plus one row in ``portfolio.models``.

Design notes
------------
* ``pyotp`` and ``segno`` are both pure Python with no runtime dependencies.
  Neither pulls in Pillow, so the Render build stays a ``pip install`` of
  wheels that never need a compiler.

* The QR is emitted as **inline SVG** rather than a PNG served from an ``<img>``.
  Inline markup needs no extra request, needs no ``img-src`` relaxation in the
  CSP we ship, and -- unlike a data: URI -- cannot be blocked by a policy that
  forgets to allow ``data:``. ``segno`` emits only ``<svg>``/``<path>`` with
  presentation attributes: no ``<style>`` block, no ``style=""`` attribute, no
  script, so it renders under the strict ``style-src`` without ``unsafe-inline``
  being any more permissive than it already is.

* TOTP codes are 6 digits = 1,000,000 combinations. The window is +/- one step
  to tolerate clock skew between Render and the phone, which is the same
  tolerance every authenticator app expects. Guessing is capped separately by
  the ``two_factor`` throttle in ``portfolio/throttle.py``.

* Backup codes are hashed with SHA-256 rather than PBKDF2. That trade-off is
  deliberate:

  - they are 64 bits from ``secrets.token_hex``, i.e. CSPRNG output, never
    user-chosen, so there is no low-entropy password to defend with a slow
    hash;
  - a database reader already gets ``secret``, which defeats TOTP outright --
    the backup codes are not the crown jewels in that scenario;
  - ``check_password`` over ten PBKDF2 hashes would cost ~1-3s of CPU *per
    attempt*, which is precisely the free CPU-exhaustion vector the login
    throttle exists to prevent.

  Online guessing stays bounded by the ``two_factor`` throttle (10 attempts /
  5 min / account), which is the threat a hash is actually asked to stop here.
"""

import hashlib
import secrets
import time
import urllib.parse

import pyotp
import segno

# Google Authenticator's default period and length. Stated explicitly in the
# otpauth URI so every app agrees with us instead of assuming its own defaults.
ISSUER = 'Dulneth Portfolio'
DIGITS = 6
PERIOD = 30
VALID_WINDOW = 1          # +/- 30s of clock skew

# How long a password-verified session may wait on the code entry screen.
# Long enough to unlock a phone and read the code, short enough that an
# abandoned tab cannot sit on a half-open session.
PENDING_TTL = 300

BACKUP_CODE_COUNT = 10
# 8 bytes -> 16 hex chars -> 64 bits, shown as xxxx-xxxx-xxxx-xxxx.
_BACKUP_BYTES = 8


def new_secret() -> str:
    """A fresh base32 TOTP secret (160 bits, RFC 4226 recommended size)."""
    return pyotp.random_base32()


def otpauth_uri(secret: str, username: str) -> str:
    """The URI an authenticator app scans.

    Built with explicit ``digits``/``period``/``algorithm`` so an app never
    falls back to a different default and starts generating codes we reject.
    Everything interpolated is percent-encoded -- a username may legally
    contain characters that would otherwise break the query string.
    """
    account = urllib.parse.quote(username, safe='')
    issuer = urllib.parse.quote(ISSUER, safe='')
    return (
        f'otpauth://totp/{issuer}:{account}'
        f'?secret={secret}'
        f'&issuer={issuer}'
        f'&algorithm=SHA1'
        f'&digits={DIGITS}'
        f'&period={PERIOD}'
    )


def qr_svg(uri: str) -> str:
    """Render the enrolment URI as inline SVG markup (trusted, server-made)."""
    # scale=8 -> 328px for a v1/v2 code: comfortably scannable on a phone
    # camera without needing the browser to upscale a blurry bitmap.
    return segno.make(uri).svg_inline(scale=8, border=2)


def verify_totp(secret: str, code: str) -> bool:
    """True if ``code`` is the current (or adjacent) code for ``secret``.

    Never raises: a malformed secret or a non-numeric code is simply invalid.
    Swallowing the exception matters because this runs on an unauthenticated
    request path, where an exception would become a 500 instead of a rejection.
    """
    code = (code or '').strip().replace(' ', '')
    if not code.isdigit() or len(code) != DIGITS or not secret:
        return False
    try:
        return bool(pyotp.TOTP(secret).verify(code, valid_window=VALID_WINDOW))
    except Exception:
        return False


# --------------------------------------------------------------- backup codes

def new_backup_codes() -> tuple[list[str], str]:
    """Generate (plaintext, storage) pairs for a fresh enrolment.

    The plaintext is returned so it can be shown to the owner exactly once;
    only the digests are persisted.
    """
    plaintext = []
    for _ in range(BACKUP_CODE_COUNT):
        raw = secrets.token_hex(_BACKUP_BYTES)          # 16 hex chars
        plaintext.append(f'{raw[0:4]}-{raw[4:8]}-{raw[8:12]}-{raw[12:16]}')
    storage = '\n'.join(hash_backup(c) for c in plaintext)
    return plaintext, storage


def hash_backup(code: str) -> str:
    """SHA-256 of a normalised backup code, hex encoded."""
    normalised = ''.join(ch for ch in (code or '').lower() if ch.isalnum())
    return hashlib.sha256(normalised.encode('utf-8')).hexdigest()


def check_backup(stored: str, code: str):
    """Return the matching stored digest, or ``None``.

    Comparison is constant-time (``hmac.compare_digest``) so the response
    cannot leak how many leading characters were right.
    """
    import hmac

    candidate = hash_backup(code)
    if not candidate:
        return None
    for line in (stored or '').splitlines():
        line = line.strip()
        if line and hmac.compare_digest(line, candidate):
            return line
    return None


def consume_backup(stored: str, matched: str) -> str:
    """Remove a used code so it cannot be replayed. One code, one login."""
    lines = [ln for ln in (stored or '').splitlines() if ln.strip() and ln.strip() != matched]
    return '\n'.join(lines)


# ------------------------------------------------------------- pending session

def set_pending(request, username: str, backend: str) -> None:
    """Mark the session as password-verified but not yet 2FA-verified.

    Nothing is authenticated at this point: ``login()`` has deliberately not
    been called, so ``request.user`` is still anonymous and every
    ``@login_required`` view still refuses. Only these two keys are set, and
    they are useless without the code that only the owner's phone can produce.
    """
    request.session['_2fa_user'] = username
    request.session['_2fa_backend'] = backend
    request.session['_2fa_started'] = int(time.time())


def pending_username(request):
    """The password-verified username, or ``None`` if absent/expired/stale."""
    username = request.session.get('_2fa_user')
    if not username:
        return None
    started = request.session.get('_2fa_started') or 0
    if time.time() - started > PENDING_TTL:
        clear_pending(request)
        return None
    return username


def clear_pending(request) -> None:
    """Drop the half-open state. Called on success, expiry and failure."""
    for key in ('_2fa_user', '_2fa_backend', '_2fa_started'):
        request.session.pop(key, None)
