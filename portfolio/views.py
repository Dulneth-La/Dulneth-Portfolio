from django.shortcuts import render, get_object_or_404, redirect
from django.core.mail import send_mail
from django.conf import settings
from django.utils.safestring import mark_safe
import logging
import markdown
from .models import Project, BlogPost
from .forms import ContactForm

logger = logging.getLogger(__name__)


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
    md = markdown.Markdown(extensions=['fenced_code', 'codehilite', 'tables', 'sane_lists'])
    post_html = md.convert(post.content)
    return render(request, 'blog_post.html', {
        'post': post,
        'content_html': mark_safe(post_html),
    })


def contact(request):
    success = False
    if request.method == 'POST':
        form = ContactForm(request.POST)
        if form.is_valid():
            contact_msg = form.save()

            # The message is already persisted above, so a mail failure must
            # not blow up the request: a visitor who filled in the form has
            # still contacted us, and the message is readable in the
            # dashboard inbox either way. Failures are logged, and Render
            # surfaces them under Logs for the request that triggered them.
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

    return render(request, 'contact.html', {'form': form, 'success': success})
