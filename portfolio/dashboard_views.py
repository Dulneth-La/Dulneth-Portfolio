from django.shortcuts import render, redirect, get_object_or_404 as _django_get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from .models import Project, BlogPost, ContactMessage
from .forms import ProjectForm, BlogPostForm
from . import throttle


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
        username = (request.POST.get('username') or '').strip()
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

        try:
            if ip is not None:
                throttle.attempt('login_ip', ip, ip_limit, ip_window)
            if username:
                throttle.attempt('login_user', username.lower(), user_limit, user_window)
        except throttle.RateLimitExceeded as exc:
            throttled_for = exc.retry_after
            error = (
                f'Too many attempts. Try again in {exc.retry_after} seconds.'
            )
        else:
            user = authenticate(request, username=username, password=password)
            if user is not None:
                # A correct password ends the guessing -- clear both counters
                # so the owner is not locked out by their own earlier typos.
                if ip is not None:
                    throttle.reset('login_ip', ip, ip_window)
                if username:
                    throttle.reset('login_user', username.lower(), user_window)
                login(request, user)
                return redirect('dashboard_index')
            error = 'Invalid username or password.'

    return render(request, 'dashboard/login.html', {
        'error': error,
        'throttled_for': throttled_for,
    })


@login_required
def dashboard_logout(request):
    logout(request)
    return redirect('dashboard_login')


@login_required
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

@login_required
def message_list(request):
    messages = ContactMessage.objects.order_by('-date_sent')
    return render(request, 'dashboard/message_list.html', {
        'messages': messages,
        'unread_count': messages.filter(is_read=False).count(),
    })


@login_required
def message_toggle_read(request, pk):
    message = get_object_or_404(ContactMessage, pk=pk)
    if request.method == 'POST':
        message.is_read = not message.is_read
        message.save(update_fields=['is_read'])
    return redirect('dashboard_message_list')


@login_required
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

@login_required
def project_list(request):
    projects = Project.objects.all()
    return render(request, 'dashboard/project_list.html', {'projects': projects})


@login_required
def project_create(request):
    if request.method == 'POST':
        form = ProjectForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('dashboard_project_list')
    else:
        form = ProjectForm()
    return render(request, 'dashboard/project_form.html', {'form': form, 'action': 'New'})


@login_required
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


@login_required
def project_delete(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if request.method == 'POST':
        project.delete()
        return redirect('dashboard_project_list')
    return render(request, 'dashboard/confirm_delete.html', {'object': project, 'type': 'project'})


# ---- Blog ----

@login_required
def blog_list(request):
    posts = BlogPost.objects.all()
    return render(request, 'dashboard/blog_list.html', {'posts': posts})


@login_required
def blog_create(request):
    if request.method == 'POST':
        form = BlogPostForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('dashboard_blog_list')
    else:
        form = BlogPostForm()
    return render(request, 'dashboard/blog_form.html', {'form': form, 'action': 'New'})


@login_required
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


@login_required
def blog_delete(request, pk):
    post = get_object_or_404(BlogPost, pk=pk)
    if request.method == 'POST':
        post.delete()
        return redirect('dashboard_blog_list')
    return render(request, 'dashboard/confirm_delete.html', {'object': post, 'type': 'blog'})
