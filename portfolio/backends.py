"""Sign in with an email address *or* a username.

Why a custom backend instead of ``ModelBackend``: the stock backend only
matches ``username``. This one tries the email first, then falls back to the
username so an existing account (or a forgotten address) can never lock the
owner out of their own site -- there is no password-reset flow here, and
building one just to make the identifier changeable would be a worse trade.

Two things matter for safety:

``exact``, never ``iexact``
    The MongoDB backend compiles ``iexact`` into ``^<value>$`` as a *regex*
    without escaping it (``django_mongodb_backend/base.py``), so a ``.`` in an
    email would match any character. ``exact`` compiles to a plain ``{field:
    value}`` comparison, so we normalise to lower case ourselves instead.

One guess per attempt
    A wrong identifier must not leak whether an account exists, so the failure
    path runs a dummy hash comparison -- the same trick Django's own
    ``ModelBackend`` uses -- which keeps "unknown email" and "wrong password"
    indistinguishable in time as well as in the message.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

User = get_user_model()


class EmailOrUsernameBackend(ModelBackend):
    """Authenticate against ``email`` first, then ``username``."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = (username or "").strip()
        if not identifier or password is None:
            return None

        user = None
        try:
            user = User.objects.get(email__exact=identifier.lower())
        except User.DoesNotExist:
            pass
        except User.MultipleObjectsReturned:
            # Two accounts claim the same address: refuse rather than guess
            # which one is signing in.
            return None

        if user is None:
            try:
                user = User.objects.get(username__exact=identifier)
            except (User.DoesNotExist, User.MultipleObjectsReturned):
                user = None

        if user is None:
            # Nothing matched. Burn one hash so an unknown identifier costs the
            # same time as a known one with a bad password.
            User().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
