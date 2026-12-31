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
from portfolio.models import Project, BlogPost, ContactMessage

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
    print('\n--- malformed primary keys -> 404, never 500 ---')
    for path in [
        '/dashboard/blog/not-an-objectid/edit/',
        '/dashboard/blog/zzz/delete/',
        '/dashboard/projects/123/edit/',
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

    print('\n--- admin surface disabled by default ---')
    resp = client.get('/admin/')
    _check('GET /admin/ -> 404 (ENABLE_ADMIN off)', resp.status_code == 404)

    # ------------------------------------------------------------------
    # CV download
    # ------------------------------------------------------------------
    # The CV is a static asset referenced through {% static %}, so a typo in
    # the path would only show up as a 404 for a recruiter clicking the
    # button. Assert both halves: the template really links it, and the
    # file it resolves to really exists.
    print('\n--- CV download ---')
    from pathlib import Path as _Path
    from django.contrib.staticfiles.storage import staticfiles_storage

    _cv_logical = 'files/dulneth-lahiru-resume.pdf'
    _cv_file = _Path(__file__).resolve().parent.parent / 'static' / _cv_logical

    _check('CV source file exists', _cv_file.is_file())
    if _cv_file.is_file():
        _check('CV file is a real PDF',
               _cv_file.read_bytes()[:5] == b'%PDF-')
        _check('CV file is a sane size (not truncated)',
               _cv_file.stat().st_size > 10_000)

    _check('CV registered with the static storage',
           staticfiles_storage.exists(_cv_logical))

    _cv_url = staticfiles_storage.url(_cv_logical)
    _check('CV url served from /static/', _cv_url.startswith('/static/'))

    for _page in ('/', '/about/'):
        _html = client.get(_page).content.decode('utf-8', 'replace')
        _check(f'{_page} offers the CV download',
               f'href="{_cv_url}"' in _html)
        # The anchor carries class= between href and download, so match the
        # whole tag rather than assuming adjacent attributes.
        _anchor = _re.search(
            rf'<a\b[^>]*href="{_re.escape(_cv_url)}"[^>]*>', _html)
        _check(f'{_page} CV link forces a download',
               bool(_anchor) and ' download' in _anchor.group(0))

    _nav = client.get('/blog/').content.decode('utf-8', 'replace')
    _check('nav exposes the CV on every page', f'href="{_cv_url}"' in _nav)

    print('\n--- login brute-force throttle ---')
    _cache.clear()
    client.logout()
    throttled = False
    _trace = []
    for _i in range(15):
        r = client.post('/dashboard/login/', {
            'username': 'no-such-account',
            'password': 'wrong-password',
        })
        _body = r.content.decode('utf-8', 'replace')
        _state = ('THROTTLED' if 'Too many attempts' in _body
                  else 'redirect' if r.status_code in (301, 302)
                  else 'creds-rejected' if 'Invalid username or password' in _body
                  else 'OTHER')
        # Keep a short body excerpt: a 500 here would look identical to a
        # plain miss without it, and a 302 means the client was still
        # authenticated (i.e. logout() did not take).
        _trace.append(f'{_i + 1}:{r.status_code}:{_state}:{_body[:70]!r}')
        if 'Too many attempts' in _body:
            throttled = True
            break
    _check('login lockout engages before 15 attempts', throttled)
    if not throttled:
        print(f'  diag trace: {" | ".join(_trace)}')
    # Once throttled the response must be the lockout message, not an auth
    # verdict -- otherwise the counter still tells an attacker whether a
    # guessed username exists.
    if throttled:
        _check('lockout masks the auth verdict',
               'Invalid username or password' not in r.content.decode('utf-8', 'replace'))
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

finally:
    # ---------------------------------------------------------- cleanup
    for obj in reversed(CREATED):
        try:
            obj.delete()
        except Exception:
            print(f'  warn could not delete {obj!r}', file=sys.stderr)
    # Any contact message created by the POST above.
    ContactMessage.objects.filter(subject='Hello from the smoke test').delete()

print('\n' + '=' * 62)
print(f'PASSED: {passed}   FAILED: {len(failures)}')
if failures:
    print('\nFailures:')
    for f in failures:
        print('  -', f)
    sys.exit(1)
print('ALL GREEN')
