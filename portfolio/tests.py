"""Smoke test: render every public + dashboard route through Django's test client.

Run directly:  python portfolio/tests.py

Everything this script creates is deleted again in the ``finally`` block, so the
development database is left exactly as it was found.
"""
import os
import sys
import traceback

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

import django
django.setup()

from django.test import Client
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from portfolio.models import Project, BlogPost, ContactMessage, TwoFactor, AdminRequest
from django.contrib.auth.hashers import check_password

# Rate-limit counters (portfolio/throttle.py) live in the cache and persist
# for the life of the process. The suite makes several login and contact
# POSTs, so without a reset a previous run's attempts -- or an earlier
# section of this same run -- could exhaust a limit and turn a legitimate
# assertion into a false failure.
cache.clear()

# Django's test client sends Host: testserver, which must be allowlisted.
settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['testserver']

# With DEBUG on, Django substitutes its technical debug pages for
# templates/404.html and templates/500.html, so the error-page assertions
# below would never exercise the real templates. Run the suite the way
# production runs.
settings.DEBUG = False

# ---------------------------------------------------------------------------
# HARD GUARD: this suite must never be able to send real mail.
# ---------------------------------------------------------------------------
# The project loads .env, so real SMTP credentials are present on every
# local run. The contact view therefore takes its send_mail() branch
# (IS_RENDER false, no WEB3FORMS key) and would email the owner for every
# contact POST the suite makes.
#
# This is set ONCE, here, and is deliberately NEVER restored: an earlier
# version swapped to locmem inside one section and restored SMTP in its
# ``finally``, which meant any section added afterwards silently went back
# to real delivery. That shipped once and produced a few hundred unwanted
# emails. Keeping it permanent makes that class of mistake impossible.
settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

client = Client()
CREATED = []          # objects to delete afterwards
failures = []
passed = 0


def track(obj):
    CREATED.append(obj)
    return obj


def run(method, path, expect_status=None, authenticated=False):
    global passed
    try:
        resp = getattr(client, method.lower())(path)
        status = resp.status_code
        expected = expect_status or (404 if 'nonexistent-404' in path else 200)
        _ = resp.content.decode('utf-8', 'replace')   # forces template rendering

        if status != expected:
            failures.append(f'{method} {path} -> {status} (expected {expected})')
            print(f'  FAIL {method:4} {path:45} -> {status}')
        else:
            passed += 1
            print(f'  ok   {method:4} {path:45} -> {status}')
    except Exception:
        failures.append(f'{method} {path} -> EXCEPTION')
        print(f'  ERR  {method:4} {path:45}')
        traceback.print_exc()


try:
    # ---------------------------------------------------------------- seed
    proj, made = Project.objects.get_or_create(
        title='__smoke_test_project__',
        defaults=dict(
            description='Temporary project created by the smoke test.',
            technologies='Python, Django',
            github_url='https://github.com/Dulneth-La',
            featured=True,
        ),
    )
    if made:
        track(proj)

    post, made = BlogPost.objects.get_or_create(
        slug='__smoke-test-writeup__',
        defaults=dict(
            title='__Smoke Test Writeup__',
            category='CTF',
            difficulty='Easy',
            summary='Temporary writeup created by the smoke test.',
            content=(
                '# Intro\n\nSome intro.\n\n'
                '## Step One\n\nBody one.\n\n'
                '## Step Two\n\nBody two.\n\n'
                '```python\nprint("hi")\n```\n\n'
                '| a | b |\n|---|---|\n| 1 | 2 |\n'
            ),
        ),
    )
    if made:
        track(post)

    user, made = User.objects.get_or_create(
        username='__smoke_test_user__',
        defaults=dict(is_staff=True, is_superuser=True),
    )
    if made:
        user.set_password('smoketest-pass-123')
        user.save()
        track(user)

    # ------------------------------------------------------------ public
    print('\n--- public routes ---')
    for path in [
        '/', '/about/', '/projects/',
        '/blog/', '/blog/?category=CTF', '/blog/?category=Lab',
        '/blog/?category=bogus', f'/blog/{post.slug}/',
        '/contact/', '/dashboard/login/',
    ]:
        run('GET', path)

    run('GET', '/nonexistent-404/', expect_status=404)

    # ------------------------------------------------- dashboard (logged out)
    print('\n--- dashboard routes (logged out -> redirect to login) ---')
    dash_paths = [
        '/dashboard/',
        '/dashboard/projects/', '/dashboard/projects/new/',
        f'/dashboard/projects/{proj.pk}/edit/', f'/dashboard/projects/{proj.pk}/delete/',
        '/dashboard/blog/', '/dashboard/blog/new/',
        f'/dashboard/blog/{post.pk}/edit/', f'/dashboard/blog/{post.pk}/delete/',
        '/dashboard/messages/', '/dashboard/messages/999999/delete/',
        '/dashboard/security/', '/dashboard/security/setup/',
        '/dashboard/admins/',
    ]
    for path in dash_paths:
        resp = client.get(path)
        loc = resp.get('Location', '')
        if resp.status_code == 302 and '/dashboard/login/' in loc:
            passed += 1
            print(f'  ok   GET  {path:45} -> 302 login')
        else:
            failures.append(f'GET {path} -> {resp.status_code} (expected 302 to login)')
            print(f'  FAIL GET  {path:45} -> {resp.status_code}')

    # --------------------------------------------------- dashboard (logged in)
    print('\n--- dashboard routes (authenticated) ---')
    if client.login(username=user.username, password='smoketest-pass-123'):
        passed += 1
        print('  ok   login')
    else:
        failures.append('dashboard login failed')
        print('  FAIL dashboard login')

    for path in dash_paths:
        if '/delete/' in path and '999999' not in path:
            run('GET', path, expect_status=200)   # confirmation page renders
        elif '999999' in path:
            run('GET', path, expect_status=404)   # unknown message -> 404
        else:
            run('GET', path)

    # ------------------------------------------------ malformed primary keys
    # <str:pk> accepts any string so that MongoDB ObjectIds and SQLite integer
    # ids both reverse correctly. An unparseable id must still be a 404, not a
    # 500 from the field's conversion error.
    #
    # Every id here must be genuinely unparseable. An earlier version used
    # "/dashboard/projects/123/edit/" for the project: 123 parses perfectly
    # well as an SQLite integer, so it only 404'd by luck -- and once the
    # local database had grown enough rows for a test project to land on pk
    # 123, the assertion flipped to 200 and the suite went red on a test that
    # was supposed to be about malformed input.
    print('\n--- malformed primary keys -> 404, never 500 ---')
    for path in [
        '/dashboard/blog/not-an-objectid/edit/',
        '/dashboard/blog/zzz/delete/',
        '/dashboard/projects/not-an-objectid/edit/',
        '/dashboard/messages/notanid/read/',
    ]:
        resp = client.get(path)
        if resp.status_code == 404:
            passed += 1
            print(f'  ok   GET  {path:45} -> 404')
        else:
            failures.append(f'GET {path} -> {resp.status_code} (expected 404)')
            print(f'  FAIL GET  {path:45} -> {resp.status_code}')

    # --------------------------------------------------------- error pages
    # These must render while DEBUG is off, because that is the only time
    # Django uses them at all.
    print('\n--- error pages ---')
    for path, status, marker in [
        ('/this-route-does-not-exist/', 404, 'Signal lost'),
        ('/this-route-does-not-exist/', 404, 'dulneth://status/'),
    ]:
        resp = client.get(path)
        body = resp.content.decode('utf-8', 'replace')
        if resp.status_code == status and marker in body:
            passed += 1
            print(f'  ok   GET  {path:45} -> {status} + "{marker}"')
        else:
            failures.append(f'error page {path} -> {resp.status_code}, marker {marker!r} present={marker in body}')
            print(f'  FAIL GET  {path:45} -> {resp.status_code}, marker present={marker in body}')

    # The 500 page is rendered with an empty context, so verify it renders at
    # all rather than through a real server error.
    from django.template.loader import render_to_string
    try:
        page = render_to_string('500.html')
        if 'System fault' in page and 'dulneth://status/' in page:
            passed += 1
            print('  ok   500.html renders with an empty context')
        else:
            failures.append('500.html missing expected content')
            print('  FAIL 500.html missing expected content')
    except Exception:
        failures.append('500.html failed to render')
        print('  FAIL 500.html failed to render')
        traceback.print_exc()

    # -------------------------------------------------------------- POSTs
    print('\n--- POST: contact form ---')

    # EMAIL_BACKEND is already pinned to locmem for the whole run (see the
    # hard guard at the top of this file) and is never restored, so these
    # POSTs can only append to mail.outbox -- never reach the network.
    original_access_key = settings.WEB3FORMS_ACCESS_KEY
    original_is_render = settings.IS_RENDER

    # Belt and braces: if anything ever flipped the backend back to SMTP,
    # fail loudly here rather than silently emailing the owner.
    assert settings.EMAIL_BACKEND.endswith('locmem.EmailBackend'), (
        f'email backend is {settings.EMAIL_BACKEND!r}, expected locmem'
    )

    try:
        # Case 1 -- no Web3Forms key: local SMTP is the delivery channel, and
        # the page must NOT ship the browser-side email handler (there is no
        # key to ship it with).
        settings.WEB3FORMS_ACCESS_KEY = ''
        settings.IS_RENDER = False

        resp = client.post('/contact/', {
            'name': 'Smoke Test',
            'email': 'smoke@example.com',
            'subject': 'Hello from the smoke test',
            'message': 'Testing the form end to end.',
        })
        body = resp.content.decode('utf-8', 'replace')
        if resp.status_code == 200 and ('sent successfully' in body or 'Please fix' in body):
            passed += 1
            print('  ok   POST /contact/ -> rendered (success or handled errors)')
        else:
            failures.append(f'POST /contact/ -> {resp.status_code}')
            print(f'  FAIL POST /contact/ -> {resp.status_code}')

        outbox = getattr(mail, 'outbox', [])
        if len(outbox) == 1:
            passed += 1
            print('  ok   no key -> exactly 1 notification handed to SMTP')
        else:
            failures.append(f'expected 1 queued email, got {len(outbox)}')
            print(f'  FAIL queued emails -> {len(outbox)} (expected 1)')

        if 'api.web3forms.com' not in body:
            passed += 1
            print('  ok   no key -> Web3Forms handler omitted from page')
        else:
            failures.append('Web3Forms handler rendered without a key')
            print('  FAIL Web3Forms handler rendered without a key')

        # Case 2 -- key configured: the browser-side handler is rendered
        # (key included) and server-side SMTP is skipped, otherwise every
        # submission would produce two notifications.
        settings.WEB3FORMS_ACCESS_KEY = 'test-access-key'

        resp = client.get('/contact/')
        body = resp.content.decode('utf-8', 'replace')
        # escapejs renders a UUID-style key's hyphens as -, which is correct
        # (it guarantees the value cannot break out of the JS string), so
        # accept either the raw or the escaped spelling.
        key_rendered = (
            'test-access-key' in body
            or 'test\\u002Daccess\\u002Dkey' in body
        )
        if 'api.web3forms.com/submit' in body and key_rendered:
            passed += 1
            print('  ok   key set -> Web3Forms handler + key rendered')
        else:
            failures.append('Web3Forms handler/key missing from /contact/')
            print('  FAIL Web3Forms handler/key missing from /contact/')

        before = len(getattr(mail, 'outbox', []))
        resp = client.post('/contact/', {
            'name': 'Smoke Test',
            'email': 'smoke@example.com',
            'subject': 'Hello from the smoke test',
            'message': 'Testing the form end to end.',
        })
        after = len(getattr(mail, 'outbox', []))
        if resp.status_code == 200 and after == before:
            passed += 1
            print('  ok   key set -> SMTP skipped (no duplicate notification)')
        else:
            failures.append(f'key set: status={resp.status_code}, emails {before}->{after}')
            print(f'  FAIL key set -> status={resp.status_code}, emails {before}->{after}')

        # Case 3 -- Render free plan: outbound SMTP ports 25/465/587 are
        # blocked there, so attempting a send only burns EMAIL_TIMEOUT
        # seconds per submission. It must be skipped outright.
        settings.WEB3FORMS_ACCESS_KEY = ''
        settings.IS_RENDER = True

        before = len(getattr(mail, 'outbox', []))
        resp = client.post('/contact/', {
            'name': 'Smoke Test',
            'email': 'smoke@example.com',
            'subject': 'Hello from the smoke test',
            'message': 'Testing the form end to end.',
        })
        after = len(getattr(mail, 'outbox', []))
        if resp.status_code == 200 and after == before:
            passed += 1
            print('  ok   IS_RENDER -> SMTP skipped (blocked ports, no hang)')
        else:
            failures.append(f'IS_RENDER: status={resp.status_code}, emails {before}->{after}')
            print(f'  FAIL IS_RENDER -> status={resp.status_code}, emails {before}->{after}')

        # On Render the message must still be recorded, because the
        # dashboard inbox is the only delivery channel that is guaranteed.
        if ContactMessage.objects.filter(subject='Hello from the smoke test').count() >= 3:
            passed += 1
            print('  ok   every case persisted a message to the database')
        else:
            failures.append('a contact POST did not persist its message')
            print('  FAIL a contact POST did not persist its message')

    finally:
        # EMAIL_BACKEND is intentionally NOT restored -- see the hard guard
        # at the top of this file. Restoring it here is what caused the
        # suite to email the owner on every later section.
        settings.WEB3FORMS_ACCESS_KEY = original_access_key
        settings.IS_RENDER = original_is_render

    print('\n--- POST: mark message read ---')
    msg = ContactMessage.objects.order_by('-date_sent').first()
    if msg:
        resp = client.post(f'/dashboard/messages/{msg.pk}/read/')
        if resp.status_code == 302:
            passed += 1
            print('  ok   POST mark-read -> 302')
        else:
            failures.append(f'mark-read -> {resp.status_code}')
            print(f'  FAIL mark-read -> {resp.status_code}')
    else:
        print('  skip no messages in database')

    # ------------------------------------------------------------------
    # Security hardening
    # ------------------------------------------------------------------
    import re as _re
    from django.core.cache import cache as _cache

    def _check(label, condition):
        # Module-level script, so this is a global (not nonlocal) binding.
        global passed
        if condition:
            passed += 1
            print(f'  ok   {label}')
        else:
            failures.append(label)
            print(f'  FAIL {label}')

    print('\n--- security headers ---')
    resp = client.get('/about/')
    csp = resp.headers.get('Content-Security-Policy', '')
    body = resp.content.decode('utf-8', 'replace')

    _check('CSP header present', bool(csp))
    _check("CSP script-src requires a nonce",
           "script-src 'self' 'nonce-" in csp)
    _check("CSP forbids framing (frame-ancestors 'none')",
           "frame-ancestors 'none'" in csp)
    _check('CSP allows only the Web3Forms endpoint to be called',
           'connect-src \'self\' https://api.web3forms.com' in csp
           and 'connect-src' in csp)
    _check("CSP blocks plugins (object-src 'none')", "object-src 'none'" in csp)
    _check("CSP restricts <base> (base-uri 'self')", "base-uri 'self'" in csp)
    _check("CSP restricts forms to this origin", "form-action 'self'" in csp)
    _check('X-Permitted-Cross-Domain-Policies: none',
           resp.headers.get('X-Permitted-Cross-Domain-Policies') == 'none')
    _check('X-Content-Type-Options: nosniff',
           resp.headers.get('X-Content-Type-Options') == 'nosniff')
    _check('X-Frame-Options: DENY',
           resp.headers.get('X-Frame-Options') == 'DENY')
    _check('Permissions-Policy disables camera/microphone/geolocation',
           'camera=()' in (resp.headers.get('Permissions-Policy') or '')
           and 'microphone=()' in (resp.headers.get('Permissions-Policy') or ''))

    # The nonce in the page must be the nonce in the header, otherwise the
    # browser blocks our own inline script and the site loses JS entirely.
    nonce = _re.search(r"script-src 'self' 'nonce-([^']+)'", csp)
    _check('CSP nonce extracted', bool(nonce))
    if nonce:
        _check('inline script carries the matching nonce',
               f'nonce="{nonce.group(1)}"' in body)

    print('\n--- stored XSS sanitisation ---')
    xss_payload = (
        'Hello <script>alert(document.cookie)</script> world\n\n'
        'Look <img src=x onerror=alert(1)> here\n\n'
        '[click me](javascript:alert(1))\n\n'
        '<iframe src="https://evil.example"></iframe>\n'
    )
    xss_post = track(BlogPost.objects.create(
        title='XSS probe',
        slug='xss-probe-security-test',
        summary='Sanitiser probe -- must not execute',
        content=xss_payload,
    ))
    resp = client.get('/blog/xss-probe-security-test/')
    xss_body = resp.content.decode('utf-8', 'replace')
    _check('malicious post renders (200)', resp.status_code == 200)
    for marker, label in [
        ('<script>', 'script tag stripped'),
        ('onerror=', 'event handler stripped'),
        ('javascript:', 'javascript: URL stripped'),
        ('<iframe', 'iframe stripped'),
    ]:
        _check(f'XSS: {label}', marker not in xss_body)

    print('\n--- error pages carry no inline handlers ---')
    resp = client.get('/this-route-does-not-exist/')
    err_body = resp.content.decode('utf-8', 'replace')
    _check('404 has no inline onclick', 'onclick=' not in err_body)
    _check('404 loads the external error.js', 'error.js' in err_body)

    # ---------------------------------------------------- template leakage
    # Django's lexer compiles tag_re WITHOUT re.DOTALL, so a {# ... #}
    # comment that wraps onto a second line never matches and is printed
    # onto the page verbatim -- which is how a comment ended up visible on
    # the 2FA setup screen, dragging an <img> inside it into the DOM. Any
    # surviving opener is an authoring mistake, so assert none do.
    print('\n--- no template syntax leaks into rendered pages ---')
    _leak_markers = ('{#', '{%', '{{')
    for _page in ('/', '/about/', '/projects/', '/blog/', '/contact/',
                  '/this-route-does-not-exist/'):
        _html = client.get(_page).content.decode('utf-8', 'replace')
        _leaks = [m for m in _leak_markers if m in _html]
        _check(f'{_page} renders with no template syntax'
               + (f' -- leaked {",".join(_leaks)}' if _leaks else ''),
               not _leaks)
    _leaks = [m for m in _leak_markers if m in render_to_string('500.html')]
    _check('500.html renders with no template syntax'
           + (f' -- leaked {",".join(_leaks)}' if _leaks else ''),
           not _leaks)

    # Every form on the site POSTs, so no template may opt out of the
    # referrer: Chromium answers a no-referrer page with "Origin: null" on
    # the next submission and Django rejects it with a 403. The site-wide
    # "Referrer-Policy: same-origin" header already stops cross-origin
    # leakage, so the meta is both redundant and fatal. Checked at source
    # level because the code screen is only reachable mid-sign-in.
    from pathlib import Path as _Tpl
    _tpl_root = _Tpl(__file__).resolve().parent.parent / 'templates'
    _refusers = [p.name for p in _tpl_root.rglob('*.html')
                 if 'name="referrer"' in p.read_text(encoding='utf-8')]
    _check('no template opts out of the referrer'
           + (f' -- {",".join(_refusers)}' if _refusers else ''),
           not _refusers)

    print('\n--- admin surface disabled by default ---')
    resp = client.get('/admin/')
    _check('GET /admin/ -> 404 (ENABLE_ADMIN off)', resp.status_code == 404)

    print('\n--- login brute-force throttle ---')
    _cache.clear()
    client.logout()
    throttled = False
    _trace = []
    # 30 attempts, not 10+1. The counter is a FIXED window keyed on the
    # current 300s slice, so a loop that straddles a slice boundary splits its
    # attempts across two counters -- 8 in one and 7 in the next means neither
    # ever reaches the limit of 10 and the lockout looks broken. 30 attempts
    # finish in a few seconds and guarantee one slice sees at least 15, so the
    # assertion no longer depends on where the clock happens to be.
    for _i in range(30):
        r = client.post('/dashboard/login/', {
            'email': 'no-such-account',
            'password': 'wrong-password',
        })
        _body = r.content.decode('utf-8', 'replace')
        _state = ('THROTTLED' if 'Too many attempts' in _body
                  else 'redirect' if r.status_code in (301, 302)
                  else 'creds-rejected' if 'Invalid email or password' in _body
                  else 'OTHER')
        # Keep a short body excerpt: a 500 here would look identical to a
        # plain miss without it, and a 302 means the client was still
        # authenticated (i.e. logout() did not take).
        _trace.append(f'{_i + 1}:{r.status_code}:{_state}:{_body[:70]!r}')
        if 'Too many attempts' in _body:
            throttled = True
            break
    _check('login lockout engages within 30 attempts', throttled)
    if not throttled:
        print(f'  diag trace: {" | ".join(_trace)}')
    # Once throttled the response must be the lockout message, not an auth
    # verdict -- otherwise the counter still tells an attacker whether a
    # guessed username exists.
    if throttled:
        _check('lockout masks the auth verdict',
               'Invalid email or password' not in r.content.decode('utf-8', 'replace'))
    _cache.clear()

    print('\n--- contact form throttle ---')
    _cache.clear()
    contact_payload = {
        'name': 'Throttle Probe',
        'email': 'probe@example.com',
        'subject': 'Throttle probe',
        'message': 'This message must never be stored.',
    }
    # This is the section that used to leak real mail: it runs AFTER the
    # contact-form block restores settings, so it inherits whatever backend
    # the process started with. Only the locmem backend ever populates
    # mail.outbox, so an outbox that grows here is proof the notifications
    # were captured in memory instead of handed to SMTP.
    _outbox_before = len(getattr(mail, 'outbox', []))
    throttled = False
    for _i in range(10):
        r = client.post('/contact/', contact_payload)
        if 'Too many messages' in r.content.decode('utf-8', 'replace'):
            throttled = True
            break
    # The attempts *before* the lockout are meant to succeed and store
    # messages, so the only meaningful measurement is whether the request
    # that was refused stores anything at all.
    at_lockout = ContactMessage.objects.filter(subject='Throttle probe').count()
    client.post('/contact/', contact_payload)
    after = ContactMessage.objects.filter(subject='Throttle probe').count()
    _check('contact lockout engages', throttled)
    _check('throttled submission stored no row', throttled and after == at_lockout)
    _check('notifications captured in mail.outbox (none sent over SMTP)',
           len(getattr(mail, 'outbox', [])) - _outbox_before == 5)
    ContactMessage.objects.filter(subject='Throttle probe').delete()
    _cache.clear()

    # ------------------------------------------------------------------
    # Two-factor authentication (RFC 6238 TOTP)
    # ------------------------------------------------------------------
    # The property that matters most here is the one that is easy to get
    # wrong: a correct password must NOT produce an authenticated session
    # when 2FA is on. Everything else (QR, backup codes, disable) is
    # secondary to that gate, so it is asserted directly rather than
    # inferred from a redirect.
    import pyotp as _pyotp
    from django.contrib.auth import get_user_model as _get_user_model
    from portfolio import twofactor as _tf

    _User = _get_user_model()
    _2fa_name = '__smoke_2fa_user__'
    _2fa_pass = '2fa-smoke-pass-123'

    _2fa_user, _made = _User.objects.get_or_create(
        username=_2fa_name, defaults=dict(is_staff=True),
    )
    if _made:
        _2fa_user.set_password(_2fa_pass)
        _2fa_user.save()
        track(_2fa_user)

    client.logout()
    _cache.clear()

    def _fresh_code(secret):
        """A code that is guaranteed NOT to verify for ``secret``."""
        candidate = _pyotp.TOTP(_pyotp.random_base32()).now()
        while _pyotp.TOTP(secret).verify(candidate, valid_window=1):
            candidate = _pyotp.TOTP(_pyotp.random_base32()).now()
        return candidate

    print('\n--- two-factor: enrolment ---')
    client.login(username=_2fa_name, password=_2fa_pass)

    r = client.get('/dashboard/security/')
    _check('security page renders with 2FA off',
           r.status_code == 200 and 'off' in r.content.decode('utf-8', 'replace').lower())

    r = client.get('/dashboard/security/setup/')
    _body = r.content.decode('utf-8', 'replace')
    _check('setup page renders', r.status_code == 200)
    _check('setup page shows a QR code', '<svg' in _body)
    _leaks = [m for m in ('{#', '{%', '{{') if m in _body]
    _check('setup page leaks no template syntax'
           + (f' -- leaked {",".join(_leaks)}' if _leaks else ''),
           not _leaks)

    # The QR is inline SVG, not an <img> to a PNG or a data: URI -- that is
    # what lets the strict CSP keep img-src as it is. Assert the markup is
    # clean so a future segno upgrade that emitted <style> would fail here
    # instead of silently being blocked in the browser.
    _qr = _re.search(r'<div class="enrol__qr">(.*?)</div>', _body, _re.S)
    _check('QR markup captured', bool(_qr))
    if _qr:
        _svg = _qr.group(1)
        _check('QR is inline SVG', _svg.strip().startswith('<svg'))
        _check('QR carries no style attribute (CSP style-src)',
               'style=' not in _svg and '<style' not in _svg)
        _check('QR carries no script', '<script' not in _svg)

    _secret = client.session.get('_2fa_setup_secret')
    _check('enrolment secret parked in the session', bool(_secret))

    _bad = _fresh_code(_secret)
    r = client.post('/dashboard/security/setup/', {'code': _bad})
    _body = r.content.decode('utf-8', 'replace')
    _check('wrong enrolment code rejected',
           r.status_code == 200 and 'not valid' in _body.lower())
    _check('wrong code leaves 2FA off',
           not TwoFactor.objects.filter(username=_2fa_name, enabled=True).exists())

    # A refresh must not invalidate the QR the owner already scanned.
    r = client.get('/dashboard/security/setup/')
    _check('refresh keeps the same secret',
           client.session.get('_2fa_setup_secret') == _secret)

    _good = _pyotp.TOTP(_secret).now()
    r = client.post('/dashboard/security/setup/', {'code': _good})
    _check('correct code enrols 2FA', r.status_code == 302)

    _rec = TwoFactor.objects.filter(username=_2fa_name).first()
    _check('2FA row persisted and enabled',
           _rec is not None and _rec.enabled is True)
    if _rec:
        track(_rec)
        _check('stored secret matches the one shown', _rec.secret == _secret)
        _hashes = [h for h in _rec.backup_codes.splitlines() if h.strip()]
        _check('10 backup codes stored as 64-char digests',
               len(_hashes) == 10 and all(len(h) == 64 for h in _hashes))

    _codes = client.session.get('_2fa_backup_codes')
    _check('10 plaintext backup codes issued',
           isinstance(_codes, list) and len(_codes) == 10)
    if _codes:
        _check('plaintext backup codes NOT persisted',
               _codes[0] not in (_rec.backup_codes if _rec else ''))

    r = client.get('/dashboard/security/')
    _body = r.content.decode('utf-8', 'replace')
    _check('security page reports 2FA on', 'is on' in _body.lower())
    _check('backup codes shown on the page', _codes and _codes[0] in _body)

    r = client.get('/dashboard/security/')
    _check('backup codes are shown only once',
           _codes and _codes[0] not in r.content.decode('utf-8', 'replace'))

    # ------------------------------------------------------- sign-in gate
    print('\n--- two-factor: sign-in gate ---')
    client.logout()
    _cache.clear()

    r = client.post('/dashboard/login/', {
        'email': _2fa_name, 'password': _2fa_pass,
    })
    _loc = r.get('Location', '')
    _check('password accepted -> sent to the code screen',
           r.status_code == 302 and '/dashboard/verify/' in _loc)
    _body = r.content.decode('utf-8', 'replace')
    _check('password alone never renders the dashboard',
           'dash-content' not in _body)

    r = client.get('/dashboard/')
    _check('session is STILL anonymous after a correct password',
           r.status_code == 302 and '/dashboard/login/' in r.get('Location', ''))

    # A page carrying <meta name="referrer" content="no-referrer"> makes
    # Chromium send "Origin: null" instead of the real origin on its next
    # form POST, and Django's CSRF middleware then rejects that POST with a
    # 403 -- which is exactly what stopped the real sign-in flow dead on the
    # code screen. SECURE_REFERRER_POLICY already emits
    # "Referrer-Policy: same-origin" on every response, which is all the
    # protection the meta was reaching for, so nothing may opt out of it.
    r = client.get('/dashboard/verify/')
    _body = r.content.decode('utf-8', 'replace')
    _check('code screen renders', r.status_code == 200)
    _check('code screen carries no no-referrer meta',
           'content="no-referrer"' not in _body)
    _check('code screen keeps the same-origin referrer policy',
           r.headers.get('Referrer-Policy') == 'same-origin')

    _bad = _fresh_code(_secret)
    r = client.post('/dashboard/verify/', {'code': _bad})
    _body = r.content.decode('utf-8', 'replace')
    _check('wrong 2FA code rejected',
           r.status_code == 200 and 'invalid code' in _body.lower())
    _check('wrong 2FA code does not authenticate',
           client.get('/dashboard/').status_code == 302)

    # Without a pending password step there is nothing to verify against, so
    # the code screen must refuse outright -- a valid code on its own can
    # never open a session.
    client.logout()
    r = client.post('/dashboard/verify/', {'code': _pyotp.TOTP(_secret).now()})
    _check('verify without a password step refuses',
           r.status_code == 302 and '/dashboard/login/' in r.get('Location', ''))

    print('\n--- two-factor: code-guessing throttle ---')
    client.logout()
    _cache.clear()
    client.post('/dashboard/login/', {'email': _2fa_name, 'password': _2fa_pass})
    _bad = _fresh_code(_secret)
    throttled = False
    _attempts = 0
    for _i in range(14):
        _attempts += 1
        r = client.post('/dashboard/verify/', {'code': _bad})
        if 'Too many attempts' in r.content.decode('utf-8', 'replace'):
            throttled = True
            break
    _check(f'2FA lockout engages (at attempt {_attempts})', throttled)
    if throttled:
        _check('lockout masks the code verdict',
               'invalid code' not in r.content.decode('utf-8', 'replace').lower())

    # ---------------------------------------------- successful verification
    print('\n--- two-factor: verification + backup codes ---')
    _cache.clear()
    client.logout()
    r = client.post('/dashboard/login/', {'email': _2fa_name, 'password': _2fa_pass})
    _check('re-login reaches the code screen',
           r.status_code == 302 and '/dashboard/verify/' in r.get('Location', ''))

    _good = _pyotp.TOTP(_secret).now()
    r = client.post('/dashboard/verify/', {'code': _good})
    _check('correct code signs in',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))
    _check('session authenticated after 2FA',
           client.get('/dashboard/').status_code == 200)

    # Backup code path -- and it must be consumed on use.
    client.logout()
    _cache.clear()
    client.post('/dashboard/login/', {'email': _2fa_name, 'password': _2fa_pass})
    r = client.post('/dashboard/verify/', {'code': _codes[0]})
    _check('backup code signs in',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))
    _check('session authenticated via backup code',
           client.get('/dashboard/').status_code == 200)

    _rec = TwoFactor.objects.filter(username=_2fa_name).first()
    _check('used backup code is burned',
           _rec is not None and _tf.hash_backup(_codes[0]) not in _rec.backup_codes)

    client.logout()
    client.post('/dashboard/login/', {'email': _2fa_name, 'password': _2fa_pass})
    r = client.post('/dashboard/verify/', {'code': _codes[0]})
    _check('burned backup code is refused',
           'invalid code' in r.content.decode('utf-8', 'replace').lower())

    # --------------------------------------------------------------- disable
    print('\n--- two-factor: disable ---')
    _cache.clear()
    client.logout()
    client.login(username=_2fa_name, password=_2fa_pass)

    r = client.get('/dashboard/security/')
    _check('security page offers a disable form',
           'Disable two-factor' in r.content.decode('utf-8', 'replace'))

    _bad = _fresh_code(_secret)
    r = client.post('/dashboard/security/disable/', {'code': _bad})
    _check('disable refuses a wrong code',
           r.status_code == 200 and 'still on' in r.content.decode('utf-8', 'replace').lower())
    _check('2FA survives a failed disable',
           TwoFactor.objects.filter(username=_2fa_name, enabled=True).exists())

    _good = _pyotp.TOTP(_secret).now()
    r = client.post('/dashboard/security/disable/', {'code': _good})
    _check('valid code disables 2FA', r.status_code == 302)
    _check('2FA row removed', not TwoFactor.objects.filter(username=_2fa_name).exists())

    client.logout()
    _cache.clear()
    r = client.post('/dashboard/login/', {'email': _2fa_name, 'password': _2fa_pass})
    _check('sign-in is password-only once 2FA is off',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    client.logout()
    _cache.clear()

    # ------------------------------------------------- admin registration
    # The contract under test: only a signed-in admin can submit, only a
    # salted hash is ever stored, and nothing becomes an account until an
    # admin accepts it -- at which point the account can actually sign in
    # with the password that was chosen for it.
    print('\n--- admin registration: submit ---')

    # Leftovers from an interrupted earlier run would make the uniqueness
    # checks below fail for the wrong reason, so clear them first.
    _new_user = '__smoke_new_admin__'
    _rej_user = '__smoke_rejected_admin__'
    _weak_user = '__smoke_weak_admin__'
    _admin_pass = 'Hn4-lantern-Cobalt-8!'
    User.objects.filter(username__in=[_new_user, _rej_user, _weak_user]).delete()
    AdminRequest.objects.filter(
        username__in=[_new_user, _rej_user, _weak_user]).delete()
    _cache.clear()

    r = client.get('/dashboard/admins/')
    _check('admin queue requires a session',
           r.status_code == 302 and '/dashboard/login/' in r.get('Location', ''))

    client.login(username=user.username, password='smoketest-pass-123')
    r = client.get('/dashboard/admins/')
    _body = r.content.decode('utf-8', 'replace')
    _check('admin queue renders for a signed-in admin', r.status_code == 200)
    _check('admin queue is linked from the sidebar', '/dashboard/admins/' in _body)
    _leaks = [m for m in _leak_markers if m in _body]
    _check('admin queue leaks no template syntax'
           + (f' -- leaked {",".join(_leaks)}' if _leaks else ''),
           not _leaks)
    _check('admin queue never prints a stored hash', 'password_hash' not in _body)

    # --- a well-formed request
    r = client.post('/dashboard/admins/', {
        'action': 'create',
        'username': _new_user,
        'password': _admin_pass,
        'password_confirm': _admin_pass,
    })
    _req = AdminRequest.objects.filter(username=_new_user).first()
    _check('a valid request is accepted', r.status_code == 302)
    _check('the request lands as pending',
           _req is not None and _req.status == AdminRequest.PENDING)
    _check('the request records who asked',
           _req is not None and _req.requested_by == user.username)
    _check('the password is stored only as a salted hash',
           _req is not None and _req.password_hash != _admin_pass
           and check_password(_admin_pass, _req.password_hash))
    _row_dump = ' '.join(
        str(getattr(_req, f.name)) for f in _req._meta.fields) if _req else ''
    _check('no plaintext password anywhere in the row',
           _admin_pass not in _row_dump)
    if _req:
        track(_req)

    # --- rejected submissions create nothing at all
    for _label, _payload in [
        ('a weak password is refused', {
            'action': 'create', 'username': _weak_user,
            'password': '123', 'password_confirm': '123'}),
        ('a mismatched confirmation is refused', {
            'action': 'create', 'username': _weak_user,
            'password': _admin_pass, 'password_confirm': _admin_pass + 'x'}),
        ('a username that already exists is refused', {
            'action': 'create', 'username': user.username,
            'password': _admin_pass, 'password_confirm': _admin_pass}),
        ('a duplicate pending request is refused', {
            'action': 'create', 'username': _new_user,
            'password': _admin_pass, 'password_confirm': _admin_pass}),
        ('an unknown action is refused', {
            'action': 'drop-everything', 'username': _weak_user,
            'password': _admin_pass, 'password_confirm': _admin_pass}),
    ]:
        r = client.post('/dashboard/admins/', _payload)
        _ok = (r.status_code == 200
               and not AdminRequest.objects.filter(
                   username=_weak_user).exists()
               and AdminRequest.objects.filter(
                   username=_new_user).count() == 1)
        _check(_label, _ok)

    # --- deciding must be a POST: a prefetched link or an <img> tag is a
    # GET, and a GET must never be able to mint an account.
    r = client.get(f'/dashboard/admins/{_req.pk}/accept/')
    _check('accepting by GET changes nothing',
           r.status_code == 302
           and AdminRequest.objects.filter(
               username=_new_user, status=AdminRequest.PENDING).exists())

    # --- accept
    print('\n--- admin registration: accept ---')
    r = client.post(f'/dashboard/admins/{_req.pk}/accept/')
    _req = AdminRequest.objects.filter(username=_new_user).first()
    _check('accepting redirects back to the queue', r.status_code == 302)
    _check('the request is marked accepted',
           _req is not None and _req.status == AdminRequest.ACCEPTED)
    _check('the decision records who decided',
           _req is not None and _req.decided_by == user.username
           and _req.decided_at is not None)
    _check('an accepted row keeps no hash', _req is not None
           and _req.password_hash == '')
    _new = User.objects.filter(username=_new_user).first()
    _check('the account exists after acceptance', _new is not None)
    if _new:
        track(_new)
    _check('the new account is active staff, not a superuser',
           _new is not None and _new.is_active and _new.is_staff
           and not _new.is_superuser)
    _check('the new account signs in with the chosen password',
           _new is not None
           and client.login(username=_new_user, password=_admin_pass))
    client.logout()

    # Back as the deciding admin: the second attempt must be refused by the
    # view, not by the login wall.
    client.login(username=user.username, password='smoketest-pass-123')
    r = client.post(f'/dashboard/admins/{_req.pk}/accept/')
    _check('a decided request cannot be accepted twice',
           r.status_code == 200 and 'already been decided'
           in r.content.decode('utf-8', 'replace'))
    _check('a second account was not created',
           User.objects.filter(username=_new_user).count() == 1)

    # --- reject
    print('\n--- admin registration: reject ---')
    client.login(username=user.username, password='smoketest-pass-123')
    client.post('/dashboard/admins/', {
        'action': 'create', 'username': _rej_user,
        'password': _admin_pass, 'password_confirm': _admin_pass,
    })
    _rej = AdminRequest.objects.filter(username=_rej_user).first()
    _check('the second request is pending',
           _rej is not None and _rej.status == AdminRequest.PENDING)
    if _rej:
        track(_rej)

    r = client.post(f'/dashboard/admins/{_rej.pk}/reject/')
    _rej = AdminRequest.objects.filter(username=_rej_user).first()
    _check('rejecting redirects back to the queue', r.status_code == 302)
    _check('the request is marked rejected',
           _rej is not None and _rej.status == AdminRequest.REJECTED
           and _rej.decided_by == user.username)
    _check('a rejected row keeps no hash',
           _rej is not None and _rej.password_hash == '')
    _check('rejecting creates no account at all',
           not User.objects.filter(username=_rej_user).exists())

    # --- the queue must not leak the credential it is holding
    r = client.get('/dashboard/admins/')
    _body = r.content.decode('utf-8', 'replace')
    _check('queue HTML never contains a password hash',
           'pbkdf2' not in _body and 'password_hash' not in _body)
    _check('queue HTML never contains the raw password',
           _admin_pass not in _body)

    # --- throttle
    print('\n--- admin registration: throttle ---')
    _cache.clear()
    _throttled = False
    _attempts = 0
    for _i in range(14):
        _attempts += 1
        r = client.post('/dashboard/admins/', {
            'action': 'create', 'username': f'__smoke_flood_{_i}__',
            'password': _admin_pass, 'password_confirm': _admin_pass,
        })
        if 'Too many attempts' in r.content.decode('utf-8', 'replace'):
            _throttled = True
            break
    _check(f'admin-request lockout engages (at attempt {_attempts})', _throttled)
    for _i in range(_attempts):
        for _row in AdminRequest.objects.filter(username=f'__smoke_flood_{_i}__'):
            track(_row)

    client.logout()
    _cache.clear()

    # ------------------------------------------------------- email sign-in
    # The identifier typed on the sign-in screen is an email address, but the
    # username has to keep working: there is no password-reset flow on this
    # site, so an identifier the owner might forget must never be the only way
    # into the dashboard.
    print('\n--- email sign-in ---')

    r = client.get('/dashboard/login/')
    _body = r.content.decode('utf-8', 'replace')
    _check('sign-in page asks for an email', 'name="email"' in _body)
    _check('sign-in page no longer posts a username field',
           'name="username"' not in _body)
    # type="email" would let the browser reject "dulneth" before the request
    # is ever sent, silently breaking the username fallback.
    _check('the identifier field is not browser-validated as an email',
           'type="email"' not in _body)
    _check('sign-in page leaks no template syntax',
           not [m for m in _leak_markers if m in _body])

    # The address-change endpoint writes the sign-in identifier, so an
    # anonymous GET or POST has to land on the sign-in screen, not on a form.
    r = client.get('/dashboard/security/email/')
    _check('the address endpoint refuses an anonymous GET',
           r.status_code == 302
           and '/dashboard/login/' in r.get('Location', ''))

    _mail_user = '__smoke_email_user__'
    _mail_addr = '__smoke_email_user@example.com'
    _mail_pass = 'Ember-Vault-77-Qz!'
    User.objects.filter(username=_mail_user).delete()
    User.objects.filter(email__exact=_mail_addr).delete()
    _eu = track(User.objects.create_user(
        username=_mail_user, email=_mail_addr, password=_mail_pass))

    def _signin(identifier, password):
        """One isolated sign-in attempt: logged out, counters cleared."""
        client.logout()
        _cache.clear()
        resp = client.post('/dashboard/login/', {
            'email': identifier, 'password': password})
        client.logout()
        _cache.clear()
        return resp

    r = _signin(_mail_addr, _mail_pass)
    _check('signing in with the email address works',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    r = _signin(_mail_addr.upper(), _mail_pass)
    _check('the address is matched however it is typed',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    r = _signin(_mail_user, _mail_pass)
    _check('the username still works as a fallback',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    _unknown = _signin('__smoke_nobody_here@example.com', 'wrong-password')
    _unknown = _unknown.content.decode('utf-8', 'replace')
    _wrongpw = _signin(_mail_addr, 'wrong-password')
    _wrongpw = _wrongpw.content.decode('utf-8', 'replace')
    _check('an unknown address gets the generic failure',
           'Invalid email or password' in _unknown)
    _check('a wrong password gets that very same message',
           'Invalid email or password' in _wrongpw)
    _check('the failure never names the field it was checking',
           'username or password' not in _unknown
           and 'username or password' not in _wrongpw)

    # --- the address has to belong to exactly one account, because the
    # backend refuses an ambiguous match rather than guessing which user it is.
    from portfolio.forms import AdminRequestForm, EmailChangeForm

    _f = AdminRequestForm(data={
        'username': '__smoke_uniq_user__', 'email': _mail_addr,
        'password': _admin_pass, 'password_confirm': _admin_pass})
    _check('the queue refuses an address an account already has',
           not _f.is_valid() and 'email' in _f.errors)

    _pend_addr = '__smoke_pending_addr@example.com'
    AdminRequest.objects.filter(email__exact=_pend_addr).delete()
    AdminRequest.objects.filter(
        username__in=['__smoke_pend_one__',
                      '__smoke_pend_two__']).delete()
    _p1 = AdminRequestForm(data={
        'username': '__smoke_pend_one__', 'email': _pend_addr,
        'password': _admin_pass, 'password_confirm': _admin_pass})
    _check('the queue accepts a fresh address', _p1.is_valid())
    # Validation alone creates nothing, so put the first request in the queue
    # for real -- the duplicate check reads rows, not form state.
    if _p1.is_valid():
        track(AdminRequest.objects.create(
            username='__smoke_pend_one__', email=_pend_addr,
            password_hash='', requested_by=user.username))
    _p2 = AdminRequestForm(data={
        'username': '__smoke_pend_two__', 'email': _pend_addr,
        'password': _admin_pass, 'password_confirm': _admin_pass})
    _check('the queue refuses a second request for the same address',
           not _p2.is_valid() and 'email' in _p2.errors)
    _f = AdminRequestForm(data={
        'username': '__smoke_no_addr__', 'email': '',
        'password': _admin_pass, 'password_confirm': _admin_pass})
    _check('the address is optional on the queue form', _f.is_valid())

    _other = track(User.objects.create_user(
        username='__smoke_other_addr__',
        email='__smoke_other_addr@example.com',
        password='Zinc-Orbit-19-Mq!'))

    _f = EmailChangeForm(data={'email': '__smoke_free_addr@example.com'},
                         user=_eu)
    _check('a free address can be adopted', _f.is_valid())
    _f = EmailChangeForm(data={'email': _mail_addr}, user=_eu)
    _check('keeping your own address is not a collision', _f.is_valid())
    _f = EmailChangeForm(data={'email': _other.email}, user=_eu)
    _check('an address that belongs to someone else is refused',
           not _f.is_valid() and 'email' in _f.errors)

    # ------------------------------------------ forced two-factor enrolment
    # An account created from the queue starts password-only. Until it has
    # proved it can produce a second factor, every management view has to send
    # it to the enrolment screen -- while the escape routes (security, setup,
    # logout) stay open, so the gate can never become a trap.
    print('\n--- forced two-factor enrolment ---')

    _gate_user = '__smoke_gated_admin__'
    _heal_user = '__smoke_heal_admin__'
    _gate_pass = 'Kilo-Prism-42-Vx!'
    _gate_addr = '__smoke_gated_addr@example.com'
    _gate_new_addr = '__smoke_gated_new_addr@example.com'
    User.objects.filter(
        username__in=[_gate_user, _heal_user]).delete()
    User.objects.filter(
        email__in=[_gate_addr, _gate_new_addr]).delete()
    AdminRequest.objects.filter(
        username__in=[_gate_user, _heal_user]).delete()
    TwoFactor.objects.filter(
        username__in=[_gate_user, _heal_user]).delete()
    _cache.clear()

    _greq = track(AdminRequest.objects.create(
        username=_gate_user, email=_gate_addr, password_hash='',
        requested_by=user.username, status=AdminRequest.ACCEPTED))
    track(User.objects.create_user(
        username=_gate_user, email=_gate_addr, password=_gate_pass,
        is_staff=True))

    client.logout()
    _cache.clear()
    r = client.post('/dashboard/login/',
                    {'email': _gate_addr, 'password': _gate_pass})
    _check('the new admin signs in with their email',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    for _p in ('/dashboard/', '/dashboard/projects/', '/dashboard/blog/',
               '/dashboard/messages/', '/dashboard/admins/'):
        r = client.get(_p)
        _check(f'gate holds on {_p}',
               r.status_code == 302
               and '/dashboard/security/setup/' in r.get('Location', ''))

    r = client.get('/dashboard/security/')
    _check('the security page stays reachable while gated',
           r.status_code == 200)

    # GET is not a write: it has to bounce back to the security page rather
    # than pretend an address was saved.
    r = client.get('/dashboard/security/email/')
    _check('the address endpoint only accepts a POST',
           r.status_code == 302
           and '/dashboard/security/' in r.get('Location', ''))

    r = client.get('/dashboard/security/setup/')
    _body = r.content.decode('utf-8', 'replace')
    _check('the enrolment screen says it is required',
           r.status_code == 200 and 'required' in _body.lower())
    _check('the enrolment screen leaks no template syntax',
           not [m for m in _leak_markers if m in _body])

    r = client.post('/dashboard/security/email/',
                    {'email': _gate_new_addr})
    _check('the sign-in address can still be changed while gated',
           r.status_code == 302)

    r = _signin(_gate_new_addr, _gate_pass)
    _check('the updated address is what signs you in next time',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))
    r = _signin(_gate_addr, _gate_pass)
    _check('the old address no longer signs you in',
           r.status_code == 200 and 'Invalid email or password'
           in r.content.decode('utf-8', 'replace'))

    client.logout()
    _cache.clear()
    r = client.post('/dashboard/login/',
                    {'email': _gate_new_addr, 'password': _gate_pass})
    _check('signing back in with the new address',
           r.status_code == 302 and '/dashboard/' in r.get('Location', ''))

    r = client.get('/dashboard/security/setup/')
    _secret = client.session.get('_2fa_setup_secret')
    r = client.post('/dashboard/security/setup/',
                    {'code': _pyotp.TOTP(_secret).now()})
    _check('the gated admin can enrol from the setup screen',
           r.status_code == 302)
    _check('enrolment marks the requirement satisfied',
           AdminRequest.objects.get(pk=_greq.pk).mfa_satisfied is True)
    r = client.get('/dashboard/')
    _check('the dashboard opens once enrolment is done',
           r.status_code == 200)

    # --- an account that already has a working second factor is never gated,
    # and Security writes the flag down so the gate stops depending on a row
    # it may not know about.
    _heal_pass = 'Nadir-Copper-63-Ts!'
    _heal_req = track(AdminRequest.objects.create(
        username=_heal_user, email='', password_hash='',
        requested_by=user.username, status=AdminRequest.ACCEPTED))
    track(User.objects.create_user(
        username=_heal_user, password=_heal_pass, is_staff=True))
    track(TwoFactor.objects.create(
        username=_heal_user, secret='JBSWY3DPEHPK3PXP', enabled=True))

    client.logout()
    _cache.clear()
    r = client.post('/dashboard/login/',
                    {'email': _heal_user, 'password': _heal_pass})
    _check('an account that already has 2FA still reaches the code screen',
           r.status_code == 302 and '/dashboard/verify/' in r.get('Location', ''))
    r = client.post('/dashboard/verify/',
                    {'code': _pyotp.TOTP('JBSWY3DPEHPK3PXP').now()})
    _check('and gets through it', r.status_code == 302)
    r = client.get('/dashboard/')
    _check('an account that already has 2FA is not gated',
           r.status_code == 200)
    r = client.get('/dashboard/security/')
    _check('security page self-heals the satisfied flag',
           r.status_code == 200
           and AdminRequest.objects.get(pk=_heal_req.pk).mfa_satisfied is True)

    client.logout()
    _cache.clear()

    # --- the queue hands the requested address to the account it creates
    print('\n--- admin registration: address on acceptance ---')

    _acc_user = '__smoke_addr_admin__'
    _acc_addr = '__smoke_addr_admin@example.com'
    User.objects.filter(username=_acc_user).delete()
    AdminRequest.objects.filter(username=_acc_user).delete()
    _cache.clear()

    client.login(username=user.username, password='smoketest-pass-123')
    r = client.post('/dashboard/admins/', {
        'action': 'create', 'username': _acc_user, 'email': _acc_addr,
        'password': _admin_pass, 'password_confirm': _admin_pass})
    _areq = AdminRequest.objects.filter(username=_acc_user).first()
    _check('a request carrying an address is accepted', r.status_code == 302)
    _check('the address is stored on the request',
           _areq is not None and _areq.email == _acc_addr)
    if _areq:
        track(_areq)

    r = client.post(f'/dashboard/admins/{_areq.pk}/accept/')
    _check('accepting redirects back to the queue', r.status_code == 302)
    _acc = User.objects.filter(username=_acc_user).first()
    _check('the created account carries the address',
           _acc is not None and _acc.email == _acc_addr)
    if _acc:
        track(_acc)
    _check('a fresh account starts with the requirement unmet',
           _areq is not None
           and AdminRequest.objects.get(pk=_areq.pk).mfa_satisfied is False)

    client.logout()
    _cache.clear()

finally:
    # ---------------------------------------------------------- cleanup
    for obj in reversed(CREATED):
        try:
            obj.delete()
        except Exception:
            print(f'  warn could not delete {obj!r}', file=sys.stderr)
    # Any contact message created by the POST above.
    ContactMessage.objects.filter(subject='Hello from the smoke test').delete()
    # The 2FA probe account's enrolment row, in case a check failed before
    # it could be tracked (a leftover row would poison the next run).
    TwoFactor.objects.filter(username='__smoke_2fa_user__').delete()
    # Same for the enrolment-gate probe accounts: the gate section enrols
    # them for real, and their TwoFactor rows are created by the view rather
    # than by the test, so nothing tracks them.
    TwoFactor.objects.filter(
        username__in=['__smoke_gated_admin__',
                      '__smoke_heal_admin__']).delete()

print('\n' + '=' * 62)
print(f'PASSED: {passed}   FAILED: {len(failures)}')
if failures:
    print('\nFailures:')
    for f in failures:
        print('  -', f)
    sys.exit(1)
print('ALL GREEN')
