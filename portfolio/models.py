from django.db import models
from django.utils.text import slugify


class Project(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField()
    technologies = models.CharField(max_length=300)
    github_url = models.URLField(blank=True)
    project_url = models.URLField(blank=True)
    featured = models.BooleanField(default=False)

    def __str__(self):
        return self.title


class BlogPost(models.Model):
    CATEGORY_CHOICES = [
        ('CTF', 'CTF Writeup'),
        ('Lab', 'Lab Exercise'),
        ('General', 'General'),
    ]

    DIFFICULTY_CHOICES = [
        ('Easy', 'Easy'),
        ('Medium', 'Medium'),
        ('Hard', 'Hard'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True, blank=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='CTF')
    difficulty = models.CharField(max_length=10, choices=DIFFICULTY_CHOICES, blank=True)
    summary = models.CharField(max_length=300, help_text='Short description shown on blog cards')
    content = models.TextField(help_text='Write your post in Markdown')
    date_published = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title

    class Meta:
        ordering = ['-date_published']


class ContactMessage(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField()
    subject = models.CharField(max_length=200)
    message = models.TextField()
    date_sent = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.name} - {self.subject}"


class TwoFactor(models.Model):
    """TOTP enrolment for the dashboard account (RFC 6238).

    Keyed on ``username`` rather than a ``OneToOneField(User)``. The natural
    design is a one-to-one to ``auth.User``, but this project runs the same
    models on two backends -- SQLite locally and MongoDB Atlas in production
    -- and a cross-table foreign key has to be resolvable by both. The
    username is already unique on ``auth.User``, so keying on a copy of it
    gives the same guarantee with no join, and the row stays meaningful even
    if the user row is ever recreated.

    ``secret`` is stored in the clear because that is inherent to TOTP: the
    server has to be able to compute the expected code. The database is
    therefore part of the trust boundary -- which is exactly why the backup
    codes are hashed (see ``portfolio/twofactor.py``) rather than stored
    alongside it.
    """

    username = models.CharField(max_length=150, unique=True)
    secret = models.CharField(max_length=64)
    enabled = models.BooleanField(default=True)
    # SHA-256 of each backup code, one per line. Never the plaintext: the
    # codes are shown to the owner exactly once, at enrolment.
    backup_codes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"2FA {self.username}"
