from django.shortcuts import render, get_object_or_404, redirect
from django.core.mail import send_mail
from django.conf import settings
from django.utils.safestring import mark_safe
import logging
import markdown
import nh3
from .models import Project, BlogPost
from .forms import ContactForm
from . import throttle

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Markdown -> safe HTML
# ---------------------------------------------------------------------------
# Python-Markdown passes raw HTML through VERBATIM: a post containing
# <script> or <img onerror=...> would have it rendered and executed by every
# visitor. Combined with mark_safe() below that is stored XSS, and because a
# stolen admin session cookie would hand over the whole dashboard, an
# injected post is a path from "one compromised account" to "site owned".
#
# So every post is run through nh3 (Rust Ammonia) with an explicit
# allowlist AFTER conversion. Anything not listed is dropped; href/src must
# use an approved scheme, so javascript: and data: URLs cannot survive.
_MD_TAGS = {
    'a', 'abbr', 'b', 'blockquote', 'br', 'code', 'dd', 'del', 'div', 'dl',
    'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q',
    's', 'samp', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody',
    'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'var',
}

# Per-tag attributes. Tags absent from this mapping get no attributes at
# all, which is what keeps event handlers (onclick, onerror, onload) and
# style="" out: they are simply never permitted anywhere.
_MD_ATTRIBUTES = {
    'a': {'href', 'title'},
    'img': {'src', 'alt', 'title', 'width', 'height'},
    # class is required by the codehilite extension (language-* + wrapper).
    'code': {'class'},
    'pre': {'class'},
    'div': {'class'},
    'span': {'class'},
    'td': {'align'},
    'th': {'align'},
    'ol': {'start'},
}

_MD_URL_SCHEMES = {'http', 'https', 'mailto'}

# Extensions deliberately exclude 'extra'/'md_in_html', which would widen the
# raw-HTML surface before sanitisation ever sees it.
_MD_EXTENSIONS = ['fenced_code', 'codehilite', 'tables', 'sane_lists']


def render_markdown(source):
    """Convert Markdown to HTML that is safe to hand to mark_safe()."""
    html = markdown.Markdown(extensions=_MD_EXTENSIONS).convert(source or '')
    return nh3.clean(
        html,
        tags=_MD_TAGS,
        attributes=_MD_ATTRIBUTES,
        url_schemes=_MD_URL_SCHEMES,
        strip_comments=True,
    )


def home(request):
    featured_posts = BlogPost.objects.all()[:3]

    projects = Project.objects.order_by('-featured', 'id')[:2]
    featured_projects = []
    for p in projects:
        tech_list = [t.strip() for t in p.technologies.split(',') if t.strip()]
        featured_projects.append({'project': p, 'tech_list': tech_list})

    return render(request, 'home.html', {
        'featured_posts': featured_posts,
        'featured_projects': featured_projects,
    })


def about(request):
    return render(request, 'about.html')


def projects(request):
    projects = Project.objects.all()
    projects_data = []
    for p in projects:
        tech_list = [t.strip() for t in p.technologies.split(',') if t.strip()]
        projects_data.append({'project': p, 'tech_list': tech_list})

    return render(request, 'projects.html', {
        'projects_data': projects_data
    })


def blog_list(request):
    posts = BlogPost.objects.all()
    category = request.GET.get('category')

    # Only honour categories we actually define, so a crafted query string
    # can't produce a pointless empty filter.
    valid_categories = {value for value, _ in BlogPost.CATEGORY_CHOICES}
    if category not in valid_categories:
        category = None

    if category:
        posts = posts.filter(category=category)

    counts = {'all': BlogPost.objects.count()}
    for value, _ in BlogPost.CATEGORY_CHOICES:
        counts[value] = BlogPost.objects.filter(category=value).count()

    return render(request, 'blog_list.html', {
        'posts': posts,
        'current_category': category,
        'counts': counts,
    })


def blog_post(request, slug):
    post = get_object_or_404(BlogPost, slug=slug)
    return render(request, 'blog_post.html', {
        'post': post,
        'content_html': mark_safe(render_markdown(post.content)),
    })


def contact(request):
    success = False
    if request.method == 'POST':
        # Rate-limit BEFORE validating or saving. A flood must never reach
        # the database or create rows: every row is a message in the inbox,
        # and with Web3Forms every submission also spends part of a 250/month
        # quota, so an unthrottled endpoint lets a script zero the allowance
        # (and the owner's inbox) for free.
        #
        # client_ip() returns None when there is no trustworthy per-client
        # address (behind the proxy without X-Forwarded-For). Sharing one
        # proxy address across every visitor would mean the fifth message
        # from anyone locks out everybody, so that case deliberately fails
        # open rather than taking the contact form down.
        ip = throttle.client_ip(request)
        if ip is not None:
            limit, window = throttle.configured('contact', 5, 600)
            try:
                throttle.attempt('contact', ip, limit, window)
            except throttle.RateLimitExceeded as exc:
                # Rendered through the form's existing non-field error block
                # rather than the messages framework -- the public templates
                # do not display Django messages, so it would be invisible.
                form = ContactForm(request.POST)
                form.add_error(
                    None,
                    f'Too many messages from this address. '
                    f'Try again in {exc.retry_after} seconds.',
                )
                return render(request, 'contact.html', {
                    'form': form,
                    'success': False,
                    'web3forms_key': settings.WEB3FORMS_ACCESS_KEY,
                })

        form = ContactForm(request.POST)
        if form.is_valid():
            contact_msg = form.save()

            # The message is already persisted above, so a mail failure must
            # not blow up the request: a visitor who filled in the form has
            # still contacted us, and the message is readable in the
            # dashboard inbox either way.
            #
            # Whether to attempt server-side SMTP at all:
            #
            #   * On Render's free plan the answer is always no. Every
            #     outbound SMTP port (25/465/587) is blocked there, so the
            #     connect would hang until EMAIL_TIMEOUT and then fail --
            #     pure wasted latency on every submission. The notification
            #     email is delivered from the visitor's browser instead
            #     (Web3Forms, see templates/contact.html).
            #   * With a Web3Forms key configured the browser already sends
            #     the email, so a server-side send would duplicate it.
            #   * Otherwise (local development, no key) plain SMTP is still
            #     the right path, and it works because the dev machine can
            #     reach Gmail.
            #
            # Failures are logged, and Render surfaces them under Logs for
            # the request that triggered them.
            if not settings.IS_RENDER and not settings.WEB3FORMS_ACCESS_KEY:
                try:
                    send_mail(
                        subject=f"Portfolio Contact: {contact_msg.subject}",
                        message=(
                            f"From: {contact_msg.name} <{contact_msg.email}>\n\n"
                            f"{contact_msg.message}"
                        ),
                        # Gmail only reliably delivers mail sent from the
                        # authenticated account, so let Django use
                        # DEFAULT_FROM_EMAIL (= EMAIL_HOST_USER).
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[settings.CONTACT_EMAIL],
                        fail_silently=False,
                    )
                except Exception:
                    logger.exception(
                        'Contact message %s was stored, but the notification '
                        'email could not be sent',
                        contact_msg.pk,
                    )

            success = True
            form = ContactForm()
    else:
        form = ContactForm()

    return render(request, 'contact.html', {
        'form': form,
        'success': success,
        # Empty key -> the template omits the Web3Forms handler entirely, so
        # an unconfigured deploy behaves exactly like the old form.
        'web3forms_key': settings.WEB3FORMS_ACCESS_KEY,
    })
