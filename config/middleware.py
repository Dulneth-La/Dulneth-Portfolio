"""Content-Security-Policy and extra hardening headers.

Why a middleware and not just settings
--------------------------------------
Django ships several of these as settings (``SECURE_CONTENT_TYPE_NOSNIFF``,
``X_FRAME_OPTIONS``, ``SECURE_REFERRER_POLICY``) and they are already set in
``config/settings.py``. What it does *not* ship is a CSP, because a CSP has
to be different for every site: it must name exactly the origins this app
talks to and nothing else.

The policy here is deliberately strict, and each allowance exists for a
concrete reason:

``script-src 'self' 'nonce-…'``
    The important one. Inline scripts are only allowed if the server signed
    them with a per-request nonce, so an injected ``<script>`` or
    ``onerror=alert(1)`` from a blog post has no valid nonce and is refused
    by the browser even if it somehow reached the page. This is the second
    line of defence behind the nh3 sanitiser in ``portfolio/views.py`` --
    sanitising stops it being stored, CSP stops it executing if sanitising
    is ever bypassed.

``connect-src`` includes ``https://api.web3forms.com``
    The contact form posts there directly from the browser. Without this the
    form would silently break, which is exactly how CSP deployments go wrong:
    someone ships a policy, the feature dies, and it gets rolled back
    entirely. Naming the one allowed origin keeps the rest of the policy
    tight.

``style-src`` / ``font-src`` include Google Fonts
    ``base.html`` loads Inter / JetBrains Mono / Space Grotesk from
    fonts.googleapis.com and fonts.gstatic.com. Styles keep ``unsafe-inline``
    because the templates use inline ``style=""`` attributes; that is a
    far smaller risk than loosening ``script-src``, and it is the standard
    trade-off.

``frame-ancestors 'none'``
    Clickjacking. Redundant with ``X_FRAME_OPTIONS = DENY`` for old
    browsers, but it is the modern directive and covers them properly.

``object-src 'none'`` / ``base-uri 'self'`` / ``form-action 'self'``
    Close the classic bypasses: ``<object>``, ``<base href>`` rewriting
    relative script URLs, and forms posting credentials off-site.

Nonces are generated per request rather than per process, so one visitor's
nonce cannot be replayed against another request.
"""

import secrets

from django.utils.deprecation import MiddlewareMixin

# Origins the page is legitimately allowed to talk to. Kept as a module
# constant so the policy is auditable in one place.
_CONNECT_EXTRA = ['https://api.web3forms.com']
_STYLE_EXTRA = ['https://fonts.googleapis.com']
_FONT_EXTRA = ['https://fonts.gstatic.com']


def _nonce():
    """256 bits of CSP nonce, base64url-encoded as the spec requires."""
    return secrets.token_urlsafe(32)


class SecurityHeadersMiddleware(MiddlewareMixin):
    """Attach a per-request CSP nonce and hardening headers."""

    def process_request(self, request):
        # Exposed to templates as {{ request.csp_nonce }}. Set on the request
        # (not the response) so views and templates can read it while
        # rendering, before any response object exists.
        request.csp_nonce = _nonce()

    def process_response(self, request, response):
        nonce = getattr(request, 'csp_nonce', None)

        # Error responses (404/500) still get the policy -- they are HTML
        # too, and an attacker-controlled URL is precisely where a reflected
        # payload would land.
        if nonce:
            response['Content-Security-Policy'] = self._policy(nonce)

        # ``X-Permitted-Cross-Domain-Policies: none`` stops Adobe Flash and
        # legacy PDF readers fetching a cross-domain policy file, which is a
        # well-known way to read the page from another origin. Obsolete
        # technology, but the header costs nothing.
        response['X-Permitted-Cross-Domain-Policies'] = 'none'

        # Turn off every browser capability this site never uses. A portfolio
        # has no business reading the camera, microphone or location, so
        # disabling them shrinks the API surface available to any script that
        # ever does run -- including a future third-party embed.
        response.setdefault(
            'Permissions-Policy',
            'accelerometer=(), camera=(), geolocation=(), gyroscope=(), '
            'magnetometer=(), microphone=(), payment=(), usb=(), '
            'display-capture=(), fullscreen=(self), picture-in-picture=()',
        )

        # Belt-and-braces for browsers that ignore X-Frame-Options.
        response.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
        response.setdefault('Cross-Origin-Resource-Policy', 'same-origin')

        # CSP over HTTP would be ignored outright, so only advertise it on
        # HTTPS (i.e. production, where Render terminates TLS). Sending it
        # on plain HTTP would give a false sense of coverage locally.
        if request.scheme == 'https':
            response.setdefault(
                'Strict-Transport-Security',
                'max-age=31536000; includeSubDomains',
            )

        return response

    @staticmethod
    def _policy(nonce):
        connect = ' '.join(['\'self\'', *_CONNECT_EXTRA])
        style = ' '.join(['\'self\'', '\'unsafe-inline\'', *_STYLE_EXTRA])
        font = ' '.join(['\'self\'', *_FONT_EXTRA])

        directives = [
            "default-src 'self'",
            f"script-src 'self' 'nonce-{nonce}'",
            f"style-src {style}",
            f"font-src {font}",
            # Project screenshots are served from our own static dir, but
            # Markdown content may legitimately embed remote images, so
            # https: is allowed here (images cannot execute code).
            "img-src 'self' data: https:",
            f"connect-src {connect}",
            "form-action 'self'",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "object-src 'none'",
            "manifest-src 'self'",
            "upgrade-insecure-requests",
        ]

        # Report-only first would be the cautious rollout, but this site has
        # a tiny, fully-audited set of origins, and a policy nobody ever
        # enforces is a policy nobody ever fixes. Ship it enforced, locally
        # too, so a broken allowance surfaces during development instead of
        # after deploy.
        return '; '.join(directives)
