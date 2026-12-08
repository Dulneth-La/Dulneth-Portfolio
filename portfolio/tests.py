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
from portfolio.models import Project, BlogPost, ContactMessage

# Django's test client sends Host: testserver, which must be allowlisted.
settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['testserver']

# With DEBUG on, Django substitutes its technical debug pages for
# templates/404.html and templates/500.html, so the error-page assertions
# below would never exercise the real templates. Run the suite the way
# production runs.
settings.DEBUG = False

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

    # The suite must never reach the network. Swap in the in-memory email
    # backend and assert on mail.outbox instead of sending real mail -- the
    # project loads .env, so SMTP credentials are present and a plain run
    # would otherwise email the owner on every test execution.
    original_email_backend = settings.EMAIL_BACKEND
    original_access_key = settings.WEB3FORMS_ACCESS_KEY
    original_is_render = settings.IS_RENDER
    settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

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
        settings.EMAIL_BACKEND = original_email_backend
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
