from django.shortcuts import render, redirect, get_object_or_404 as _django_get_object_or_404
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import Http404
from django.utils import timezone
from functools import wraps
from .models import Project, BlogPost, ContactMessage, TwoFactor, AdminRequest
from .forms import (
    ProjectForm, BlogPostForm, AdminRequestForm, EmailChangeForm,
)
from . import throttle, twofactor


def get_object_or_404(model, pk):
    """Resolve a pk, returning 404 rather than 500 when it is malformed.

    Dashboard URLs accept any string pk because the id type depends on the
    database backend: SQLite uses integers, MongoDB uses 24-char hex
    ObjectIds. A value like ``123`` or ``notahexid`` is not a valid id for
    the active backend, and the field raises while converting it --
    ``ValidationError`` from MongoDB's ObjectId field, ``ValueError`` /
    ``TypeError`` from SQLite's integer field. None of those mean "row
    missing", so Django's own ``get_object_or_404`` does not turn them into
    a 404 on its own; they would surface as a 500.
    """
    try:
        return _django_get_object_or_404(model, pk=pk)
    except (ValidationError, ValueError, TypeError):
        raise Http404(f"No {model.__name__} matches the given id.")


def dashboard_login(request):
    if request.user.is_authenticated:
        return redirect('dashboard_index')
    error = None
    throttled_for = None

    if request.method == 'POST':
        # The field is named `email` because that is what the form asks for,
        # but the value is an *identifier*: it may also be a username. That
        # fallback is permanent, not a migration leftover -- there is no
        # password-reset flow on this site, so an identifier the owner might
        # forget must never be the only way in.
        identifier = (request.POST.get('email') or '').strip()
        password = request.POST.get('password') or ''

        # Two counters, both must be defeated to brute-force the account:
        #
        #   per-IP     -- stops one host hammering the endpoint. Spoofable
        #                 via X-Forwarded-For, so it is only the first line.
        #   per-user   -- stops an attacker rotating source addresses to
        #                 target one account. Cannot be spoofed, and this is
        #                 the counter that actually protects the password.
        #
        # Both are checked BEFORE authenticate() so a flood never reaches
        # the password hasher (PBKDF2 is deliberately slow -- that is what
        # makes it a free CPU-exhaustion vector if you let people trigger it
        # unthrottled).
        ip_limit, ip_window = throttle.configured('login_ip', 20, 300)
        user_limit, user_window = throttle.configured('login_user', 10, 300)

        # None = no trustworthy per-client address (behind the proxy without
        # X-Forwarded-For). The per-user counter still runs, so password
        # guessing stays limited even then.
        ip = throttle.client_ip(request)

        # Lower-cased so "Owner@Gmail.com" and "owner@gmail.com" share one
        # bucket -- otherwise casing would double the number of guesses.
        key = identifier.lower()

        try:
            if ip is not None:
                throttle.attempt('login_ip', ip, ip_limit, ip_window)
            if identifier:
                throttle.attempt('login_user', key, user_limit, user_window)
        except throttle.RateLimitExceeded as exc:
            throttled_for = exc.retry_after
            error = (
                f'Too many attempts. Try again in {exc.retry_after} seconds.'
            )
        else:
            user = authenticate(request, username=identifier, password=password)
            if user is not None:
                # A correct password ends the guessing -- clear both counters
                # so the owner is not locked out by their own earlier typos.
                if ip is not None:
                    throttle.reset('login_ip', ip, ip_window)
                if identifier:
                    throttle.reset('login_user', key, user_window)

                # Second factor. The password is correct, but the account has
                # TOTP enabled, so login() is deliberately NOT called yet:
                # only the password-verified username is written to the
                # session and the browser is sent to the code screen. The
                # session stays anonymous -- every @login_required view still
                # refuses -- until the code proves possession of the phone.
                if TwoFactor.objects.filter(
                    username=user.username, enabled=True
                ).exists():
                    twofactor.set_pending(request, user.username, user.backend)
                    return redirect('dashboard_2fa_verify')

                login(request, user)
                return redirect('dashboard_index')
            # One message for every failure -- unknown address, wrong password
            # and disabled account all read the same, so the form cannot be
            # used to discover which addresses exist.
            error = 'Invalid email or password.'

    return render(request, 'dashboard/login.html', {
        'error': error,
        'throttled_for': throttled_for,
    })


@login_required
def dashboard_logout(request):
    logout(request)
    return redirect('dashboard_login')


# ---- Enforced two-factor enrolment ----------------------------------------
#
# A password alone must never be enough to reach the management views. The
# flag lives on AdminRequest rather than being derived from TwoFactor so that
# an owner who enrols and later disables 2FA is not re-locked out of their own
# dashboard -- once somebody has proved they *can* enrol, the requirement is
# spent.

def _accepted_request(user):
    """The AdminRequest row behind this account, if it created one."""
    return AdminRequest.objects.filter(
        username=user.username, status=AdminRequest.ACCEPTED
    ).first()


def _must_enrol_2fa(user):
    """True when this account has never proved it can produce a second factor.

    Three cases say "no":

    * no accepted AdminRequest -- the account predates the queue (the owner),
      so nothing is known about how it was created and it must not be locked;
    * ``mfa_satisfied`` -- it has enrolled at least once already;
    * a TwoFactor row is already enabled -- the state the flag stands in for.

    The last check is a safety net for rows written before the flag existed.
    """
    if not user.is_authenticated:
        return False
    record = _accepted_request(user)
    if record is None or record.mfa_satisfied:
        return False
    return not TwoFactor.objects.filter(
        username=user.username, enabled=True
    ).exists()


def enrolment_required(view):
    """``login_required`` plus the enrolment gate.

    Redirects to setup instead of 403 so the new administrator sees *why* they
    are being moved, and so the way forward is always one click away.
    """
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return login_required(view)(request, *args, **kwargs)
        if _must_enrol_2fa(request.user):
            request.session['_2fa_forced'] = True
            return redirect('dashboard_2fa_setup')
        return view(request, *args, **kwargs)
    return wrapper


# ---- Two-factor authentication -------------------------------------------
#
# Four views, in the order they are hit:
#
#   setup     authenticated  -- scan the QR, confirm a code, get backup codes
#   verify    anonymous      -- second step of sign-in, between password and
#                               session. Deliberately not @login_required:
#                               the whole point is that login() has not run.
#   security  authenticated  -- status page, one-time backup codes, disable
#   disable   authenticated  -- POST only, and still needs a valid code

def _security_context(request, error=None, form=None):
    """Context for dashboard/security.html, popping any one-time material."""
    record = TwoFactor.objects.filter(
        username=request.user.username, enabled=True
    ).first()

    # Self-heal. An account that already has a working second factor has, by
    # definition, satisfied the enrolment requirement -- so write the flag down
    # rather than leaving the gate to depend on a row it may not know about.
    if record is not None:
        row = _accepted_request(request.user)
        if row is not None and not row.mfa_satisfied:
            row.mfa_satisfied = True
            row.save(update_fields=['mfa_satisfied'])

    return {
        'enabled': record is not None,
        'error': error,
        'form': form or EmailChangeForm(user=request.user),
        # The address the sign-in form accepts. Blank means "not set yet", in
        # which case the username still works as the identifier.
        'signin_email': request.user.email,
        'email_notice': request.session.pop('_email_notice', None),
        # Shown exactly once, on the first render after enrolment. Popping
        # (rather than reading) means a refresh cannot show them again.
        'backup_codes': request.session.pop('_2fa_backup_codes', None),
        'notice': request.session.pop('_2fa_notice', None),
    }


@login_required
def dashboard_security(request):
    return render(request, 'dashboard/security.html', _security_context(request))


@login_required
def dashboard_set_email(request):
    """Change the address used to sign in.

    Deliberately on the security page and deliberately not part of sign-in:
    changing an identifier should require a session that has already proved
    both factors, and it must never be reachable from the anonymous side.
    """
    if request.method != 'POST':
        return redirect('dashboard_security')

    limit, window = throttle.configured('email_change', 10, 600)
    try:
        throttle.attempt(
            'email_change', request.user.username.lower(), limit, window)
    except throttle.RateLimitExceeded as exc:
        return render(request, 'dashboard/security.html', _security_context(
            request,
            error=(f'Too many changes. Try again in {exc.retry_after} '
                   'seconds.'),
        ))

    form = EmailChangeForm(request.POST, user=request.user)
    if form.is_valid():
        request.user.email = form.cleaned_data['email']
        # update_fields keeps this to a single-column write, so it cannot
        # accidentally persist a half-edited password or staff flag.
        request.user.save(update_fields=['email'])
        throttle.reset('email_change', request.user.username.lower(), window)
        request.session['_email_notice'] = (
            f'Sign-in email set to {request.user.email}.')
        return redirect('dashboard_security')

    return render(request, 'dashboard/security.html',
                  _security_context(request, form=form))


@login_required
def dashboard_2fa_setup(request):
    username = request.user.username
    existing = TwoFactor.objects.filter(username=username).first()
    if existing and existing.enabled:
        return redirect('dashboard_security')

    error = None
    # The secret is generated on the first GET and parked in the session, so
    # a refresh (or an accidental back-navigation) does not invalidate the QR
    # the owner has already scanned.
    secret = request.session.get('_2fa_setup_secret')

    if request.method == 'POST':
        code = (request.POST.get('code') or '').strip()
        if not secret:
            # Nothing to verify against -- session was lost or cleared.
            return redirect('dashboard_2fa_setup')

        if not twofactor.verify_totp(secret, code):
            error = ('That code is not valid. Check that your phone clock is '
                     'automatic, then try the next code.')
        else:
            plaintext, storage = twofactor.new_backup_codes()
            if existing:
                existing.secret = secret
                existing.enabled = True
                existing.backup_codes = storage
                existing.save(update_fields=['secret', 'enabled', 'backup_codes'])
            else:
                TwoFactor.objects.create(
                    username=username, secret=secret,
                    enabled=True, backup_codes=storage,
                )
            request.session.pop('_2fa_setup_secret', None)
            request.session.pop('_2fa_forced', None)
            request.session['_2fa_backup_codes'] = plaintext

            # The requirement is now spent. Recording it here (rather than
            # reading TwoFactor forever) is what lets this administrator
            # disable 2FA later without being bounced back to setup.
            row = _accepted_request(request.user)
            if row is not None and not row.mfa_satisfied:
                row.mfa_satisfied = True
                row.save(update_fields=['mfa_satisfied'])

            return redirect('dashboard_security')
    elif not secret:
        secret = twofactor.new_secret()
        request.session['_2fa_setup_secret'] = secret

    return render(request, 'dashboard/2fa_setup.html', {
        'secret': secret,
        'qr_svg': twofactor.qr_svg(twofactor.otpauth_uri(secret, username)),
        'error': error,
        # True when the enrolment gate sent them here, so the page can say so
        # instead of looking like an optional extra.
        'forced': request.session.get('_2fa_forced', False),
    })


def dashboard_2fa_verify(request):
    """The code screen. Anonymous by design -- see the note above."""
    if request.user.is_authenticated:
        return redirect('dashboard_index')

    username = twofactor.pending_username(request)
    if username is None:
        # No password-verified session, or it aged out. Sending them back to
        # the password prompt is the only safe answer; a code on its own must
        # never be enough to open a session.
        return redirect('dashboard_login')

    error = None
    throttled_for = None

    if request.method == 'POST':
        code = (request.POST.get('code') or '').strip()
        limit, window = throttle.configured('two_factor', 10, 300)

        # Throttled BEFORE verification. A 6-digit code is a 1-in-10^6 guess,
        # which is only safe if guessing is expensive; without this the
        # password alone would let anyone walk the code in.
        try:
            throttle.attempt('two_factor', username.lower(), limit, window)
        except throttle.RateLimitExceeded as exc:
            throttled_for = exc.retry_after
            error = f'Too many attempts. Try again in {exc.retry_after} seconds.'
        else:
            record = TwoFactor.objects.filter(
                username=username, enabled=True
            ).first()
            if record is None:
                # 2FA was switched off between the password check and now.
                twofactor.clear_pending(request)
                return redirect('dashboard_login')

            ok = twofactor.verify_totp(record.secret, code)
            if not ok:
                matched = twofactor.check_backup(record.backup_codes, code)
                if matched:
                    ok = True
                    # Burn the code so it cannot be replayed later.
                    record.backup_codes = twofactor.consume_backup(
                        record.backup_codes, matched)
                    record.save(update_fields=['backup_codes'])

            if ok:
                backend = (request.session.get('_2fa_backend')
                           or 'django.contrib.auth.backends.ModelBackend')
                twofactor.clear_pending(request)
                try:
                    user = get_user_model().objects.get(username=username)
                except get_user_model().DoesNotExist:
                    return redirect('dashboard_login')
                login(request, user, backend=backend)
                throttle.reset('two_factor', username.lower(), window)
                return redirect('dashboard_index')

            error = 'Invalid code. Open your authenticator app and try again.'

    return render(request, 'dashboard/2fa_verify.html', {
        'username': username,
        'error': error,
        'throttled_for': throttled_for,
    })


@login_required
def dashboard_2fa_disable(request):
    if request.method != 'POST':
        return redirect('dashboard_security')

    username = request.user.username
    record = TwoFactor.objects.filter(username=username, enabled=True).first()
    if record is None:
        return redirect('dashboard_security')

    code = (request.POST.get('code') or '').strip()
    limit, window = throttle.configured('two_factor', 10, 300)

    # A stolen dashboard session must not be able to grind out the code that
    # would let it switch 2FA off for good -- that is the difference between
    # a contained session theft and permanent account takeover.
    try:
        throttle.attempt('two_factor', username.lower(), limit, window)
    except throttle.RateLimitExceeded as exc:
        return render(request, 'dashboard/security.html', _security_context(
            request,
            error=f'Too many attempts. Try again in {exc.retry_after} seconds.',
        ))

    ok = twofactor.verify_totp(record.secret, code)
    if not ok:
        matched = twofactor.check_backup(record.backup_codes, code)
        if matched:
            ok = True
            record.backup_codes = twofactor.consume_backup(
                record.backup_codes, matched)
            record.save(update_fields=['backup_codes'])

    if not ok:
        return render(request, 'dashboard/security.html', _security_context(
            request, error='That code is not valid. Two-factor is still on.'))

    record.delete()
    request.session.pop('_2fa_setup_secret', None)
    request.session.pop('_2fa_backup_codes', None)
    throttle.reset('two_factor', username.lower(), window)
    request.session['_2fa_notice'] = 'Two-factor authentication is now off.'
    return redirect('dashboard_security')


@enrolment_required
def dashboard_index(request):
    project_count = Project.objects.count()
    blog_count = BlogPost.objects.count()
    message_count = ContactMessage.objects.count()
    unread_count = ContactMessage.objects.filter(is_read=False).count()

    recent_posts = BlogPost.objects.all()[:5]
    recent_messages = ContactMessage.objects.order_by('-date_sent')[:5]

    return render(request, 'dashboard/index.html', {
        'project_count': project_count,
        'blog_count': blog_count,
        'message_count': message_count,
        'unread_count': unread_count,
        'recent_posts': recent_posts,
        'recent_messages': recent_messages,
    })


# ---- Messages ----

@enrolment_required
def message_list(request):
    messages = ContactMessage.objects.order_by('-date_sent')
    return render(request, 'dashboard/message_list.html', {
        'messages': messages,
        'unread_count': messages.filter(is_read=False).count(),
    })


@enrolment_required
def message_toggle_read(request, pk):
    message = get_object_or_404(ContactMessage, pk=pk)
    if request.method == 'POST':
        message.is_read = not message.is_read
        message.save(update_fields=['is_read'])
    return redirect('dashboard_message_list')


@enrolment_required
def message_delete(request, pk):
    message = get_object_or_404(ContactMessage, pk=pk)
    if request.method == 'POST':
        message.delete()
        return redirect('dashboard_message_list')
    return render(request, 'dashboard/confirm_delete.html', {
        'object': message.subject,
        'type': 'message',
        'subtitle': f"from {message.name} <{message.email}>",
    })


# ---- Projects ----

@enrolment_required
def project_list(request):
    projects = Project.objects.all()
    return render(request, 'dashboard/project_list.html', {'projects': projects})


@enrolment_required
def project_create(request):
    if request.method == 'POST':
        form = ProjectForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('dashboard_project_list')
    else:
        form = ProjectForm()
    return render(request, 'dashboard/project_form.html', {'form': form, 'action': 'New'})


@enrolment_required
def project_edit(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if request.method == 'POST':
        form = ProjectForm(request.POST, instance=project)
        if form.is_valid():
            form.save()
            return redirect('dashboard_project_list')
    else:
        form = ProjectForm(instance=project)
    return render(request, 'dashboard/project_form.html', {'form': form, 'action': 'Edit', 'project': project})


@enrolment_required
def project_delete(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if request.method == 'POST':
        project.delete()
        return redirect('dashboard_project_list')
    return render(request, 'dashboard/confirm_delete.html', {'object': project, 'type': 'project'})


# ---- Blog ----

@enrolment_required
def blog_list(request):
    posts = BlogPost.objects.all()
    return render(request, 'dashboard/blog_list.html', {'posts': posts})


@enrolment_required
def blog_create(request):
    if request.method == 'POST':
        form = BlogPostForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('dashboard_blog_list')
    else:
        form = BlogPostForm()
    return render(request, 'dashboard/blog_form.html', {'form': form, 'action': 'New'})


@enrolment_required
def blog_edit(request, pk):
    post = get_object_or_404(BlogPost, pk=pk)
    if request.method == 'POST':
        form = BlogPostForm(request.POST, instance=post)
        if form.is_valid():
            form.save()
            return redirect('dashboard_blog_list')
    else:
        form = BlogPostForm(instance=post)
    return render(request, 'dashboard/blog_form.html', {'form': form, 'action': 'Edit', 'post': post})


@enrolment_required
def blog_delete(request, pk):
    post = get_object_or_404(BlogPost, pk=pk)
    if request.method == 'POST':
        post.delete()
        return redirect('dashboard_blog_list')
    return render(request, 'dashboard/confirm_delete.html', {'object': post, 'type': 'blog'})


# ---- Admin registration requests -------------------------------------------
#
# The flow, in the order the UI presents it:
#
#   1. a signed-in administrator submits a username and a password for a
#      new administrator
#   2. only a salted hash is stored, and the row lands as ``pending``
#   3. /dashboard/admins/ shows that pending queue to every administrator
#   4. one of them accepts (the account is created) or rejects (nothing is)
#
# All three views are @login_required, so there is no anonymous path to this
# endpoint -- no username enumeration and no account minting from outside.
#
# Both throttles are keyed on the signed-in account rather than the client
# address: X-Forwarded-For is client-controlled, and the number that matters
# here is "how much junk can one session push into the queue".


def _admins_context(request, form=None, error=None, notice=None):
    """Render the queue.

    The two lists are partitioned and sorted in Python on purpose.
    ``filter(status=...)`` works identically on both backends, but ordering
    the decided set by ``decided_at`` does not: SQLite and MongoDB disagree
    about where NULLs land, so the same rows would come out in a different
    order depending on where the site is running. Sorting a handful of rows
    here is cheaper than a backend-specific branch.
    """
    rows = list(AdminRequest.objects.all())

    def _stamp(row):
        value = row.decided_at or row.created_at
        # Coerced to a float so a missing timestamp can never make sorted()
        # compare None against a datetime, which is a TypeError -> 500.
        return value.timestamp() if value else 0.0

    pending = sorted((r for r in rows if r.is_pending), key=_stamp, reverse=True)
    decided = sorted((r for r in rows if not r.is_pending), key=_stamp, reverse=True)

    return render(request, 'dashboard/admins.html', {
        'form': form if form is not None else AdminRequestForm(),
        'pending': pending,
        'decided': decided[:25],
        'pending_count': len(pending),
        'error': error,
        'notice': (request.session.pop('_admins_notice', None)
                   if notice is None else notice),
        'current_admin': request.user.username,
    })


@enrolment_required
def dashboard_admins(request):
    """GET: the queue. POST: submit a new request (``action=create``)."""
    if request.method != 'POST':
        return _admins_context(request)

    if request.POST.get('action') != 'create':
        return _admins_context(request, error='That action is not recognised.')

    # Counted before validation: a flood of malformed submissions must not
    # reach the form, the password validators or the database either.
    limit, window = throttle.configured('admin_request', 10, 600)
    try:
        throttle.attempt('admin_request', request.user.username.lower(),
                         limit, window)
    except throttle.RateLimitExceeded as exc:
        return _admins_context(request, error=(
            f'Too many attempts. Try again in {exc.retry_after} seconds.'))

    form = AdminRequestForm(request.POST)
    if not form.is_valid():
        # Re-rendered from the bound form so nothing typed is lost. The
        # password boxes come back empty because PasswordInput never
        # repopulates -- which is also why they are not a leak.
        return _admins_context(request, form=form)

    username = form.cleaned_data['username']
    AdminRequest.objects.create(
        username=username,
        email=form.cleaned_data['email'],
        # Hashed here, at the edge. The plaintext exists only inside this
        # one request and is never written to the session, the log or disk.
        password_hash=make_password(form.cleaned_data['password']),
        requested_by=request.user.username,
    )
    request.session['_admins_notice'] = (
        f'Request submitted for {username}. Nothing exists yet -- an '
        'administrator has to accept it from the queue below.'
    )
    return redirect('dashboard_admins')


@enrolment_required
def dashboard_admin_accept(request, pk):
    return _decide_admin_request(request, pk, accept=True)


@enrolment_required
def dashboard_admin_reject(request, pk):
    return _decide_admin_request(request, pk, accept=False)


def _decide_admin_request(request, pk, accept):
    if request.method != 'POST':
        # Deciding changes state, so it must never be reachable by GET: a
        # prefetched link or an <img> tag must not be able to approve an
        # account. (CSRF protection only covers POST in any case.)
        return redirect('dashboard_admins')

    limit, window = throttle.configured('admin_decide', 30, 600)
    try:
        throttle.attempt('admin_decide', request.user.username.lower(),
                         limit, window)
    except throttle.RateLimitExceeded as exc:
        return _admins_context(request, error=(
            f'Too many attempts. Try again in {exc.retry_after} seconds.'))

    row = get_object_or_404(AdminRequest, pk=pk)
    if not row.is_pending:
        return _admins_context(request, error=(
            'That request has already been decided.'))

    if not accept:
        row.status = AdminRequest.REJECTED
        row.decided_by = request.user.username
        row.decided_at = timezone.now()
        # A rejected request must not keep a usable credential lying around.
        row.password_hash = ''
        row.save(update_fields=[
            'status', 'decided_by', 'decided_at', 'password_hash'])
        request.session['_admins_notice'] = (
            f'Rejected the request for {row.username}. No account was created.'
        )
        return redirect('dashboard_admins')

    User = get_user_model()
    if User.objects.filter(username=row.username).exists():
        # The account appeared while this request was pending. Two accounts
        # with the same username is precisely the confusion this queue exists
        # to prevent, so refuse rather than create a look-alike.
        return _admins_context(request, error=(
            f'An account named {row.username} already exists, so this request '
            'cannot be accepted. Reject it and start again.'))

    email = (row.email or '').strip().lower()
    if email and User.objects.filter(email__exact=email).exists():
        # The address was free when the request was submitted and is not
        # now. Creating the account anyway would give two users one sign-in
        # address, and the backend refuses an ambiguous match -- which would
        # leave the new administrator unable to sign in at all.
        return _admins_context(request, error=(
            f'{email} now belongs to another account, so this request cannot '
            'be accepted as written. Reject it and submit it again with a '
            'different address.'))

    try:
        user = User(username=row.username, email=email)
        # ``password_hash`` already holds a salted make_password() digest, so
        # it is assigned straight to the field. set_password() would hash the
        # hash and lock the new administrator out for good.
        user.password = row.password_hash
        user.is_staff = True
        user.is_active = True
        user.save()
    except IntegrityError:
        # Lost the race: another administrator accepted the same row first.
        return _admins_context(request, error=(
            f'An account named {row.username} was just created by someone '
            'else, so this request is no longer needed.'))

    row.status = AdminRequest.ACCEPTED
    row.decided_by = request.user.username
    row.decided_at = timezone.now()
    row.password_hash = ''
    # mfa_satisfied stays False on purpose: this is the flag that makes the
    # new administrator enrol a second factor before the dashboard opens.
    row.save(update_fields=[
        'status', 'decided_by', 'decided_at', 'password_hash'])

    signed_in_with = email or row.username
    request.session['_admins_notice'] = (
        f'{row.username} is now an administrator and signs in with '
        f'{signed_in_with} plus the password chosen when this request was '
        'submitted. They must enrol two-factor authentication before the '
        'dashboard will open for them.'
    )
    return redirect('dashboard_admins')
