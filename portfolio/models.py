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


class AdminRequest(models.Model):
    """A request to create a new dashboard administrator.

    Why a table rather than creating the user straight away
    -------------------------------------------------------
    Creating the account on submission would hand anyone who can reach the
    form a working administrator immediately. This row sits between "somebody
    asked" and "an account exists": nothing is usable until an existing
    administrator accepts it, and the row records who asked and who decided,
    so the audit trail survives the decision.

    Why usernames instead of a foreign key to ``auth.User``
    -------------------------------------------------------
    The same reason as :class:`TwoFactor`: this project runs the same models
    on SQLite locally and on MongoDB in production, and a cross-table foreign
    key has to be resolvable by both backends. ``auth.User.username`` is
    unique, so a copy of it gives the same guarantee with no join, and the row
    still reads correctly if the user is ever deleted and recreated.

    Why a hash, and why only while the request is pending
    -----------------------------------------------------
    The requester picks the new administrator's password, so nobody has to
    hand a password over out of band -- but the plaintext is never written
    anywhere. ``make_password`` produces a salted PBKDF2 hash and only that is
    stored. The hash is blanked again the moment the request is accepted or
    rejected, so a *decided* row carries no credential at all; the only copy
    that survives is inside the account an acceptance created, exactly like
    any other user.
    """

    PENDING = 'pending'
    ACCEPTED = 'accepted'
    REJECTED = 'rejected'
    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (ACCEPTED, 'Accepted'),
        (REJECTED, 'Rejected'),
    ]

    username = models.CharField(max_length=150)
    # The sign-in identifier for the account this request will create. Blank
    # means "no address given" and the request still works -- the account can
    # be given one later from Dashboard -> Security, so a missing address can
    # never leave an accepted account unable to sign in.
    #
    # Not unique=True: adding a unique index to an existing MongoDB collection
    # fails while any document lacks the field. Uniqueness is enforced in the
    # form instead (against auth.User and against pending requests), which is
    # the only set of rows that can actually collide.
    email = models.EmailField(blank=True, default='')
    # django.contrib.auth.hashers.make_password() output, never plaintext.
    # 128 is the same length auth.User.password allows.
    password_hash = models.CharField(max_length=128, blank=True)
    requested_by = models.CharField(max_length=150)
    # Set once the accepted administrator has enrolled a second factor. It is
    # what stops a fresh account from being password-only: until this is True
    # (or a TwoFactor row exists) the management views redirect to setup. Kept
    # as a flag rather than derived from TwoFactor so that disabling 2FA later
    # does not re-lock an account whose owner has already proved they can
    # enrol -- see dashboard_views._must_enrol_2fa().
    mfa_satisfied = models.BooleanField(default=False)
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=PENDING, db_index=True)
    decided_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    @property
    def is_pending(self):
        return self.status == self.PENDING

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"AdminRequest {self.username} ({self.status})"
