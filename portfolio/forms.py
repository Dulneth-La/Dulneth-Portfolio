from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from .models import Project, BlogPost, ContactMessage, AdminRequest


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ['title', 'description', 'technologies', 'github_url', 'project_url', 'featured']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'dash-input', 'placeholder': 'Project title'}),
            'description': forms.Textarea(attrs={'class': 'dash-input', 'rows': 4, 'placeholder': 'Describe your project...'}),
            'technologies': forms.TextInput(attrs={'class': 'dash-input', 'placeholder': 'Python, Django, JavaScript'}),
            'github_url': forms.URLInput(attrs={'class': 'dash-input', 'placeholder': 'https://github.com/...'}),
            'project_url': forms.URLInput(attrs={'class': 'dash-input', 'placeholder': 'https://...'}),
            'featured': forms.CheckboxInput(attrs={'class': 'dash-checkbox'}),
        }


class BlogPostForm(forms.ModelForm):
    class Meta:
        model = BlogPost
        fields = ['title', 'category', 'difficulty', 'summary', 'content']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'dash-input', 'placeholder': 'e.g. HackTheBox - Jerry'}),
            'category': forms.Select(attrs={'class': 'dash-select'}),
            'difficulty': forms.Select(attrs={'class': 'dash-select'}),
            'summary': forms.TextInput(attrs={'class': 'dash-input', 'placeholder': 'Short description for blog cards...'}),
            'content': forms.Textarea(attrs={'class': 'dash-input dash-textarea', 'rows': 15, 'placeholder': 'Write your walkthrough in Markdown...'}),
        }


class ContactForm(forms.ModelForm):
    class Meta:
        model = ContactMessage
        fields = ['name', 'email', 'subject', 'message']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'contact-input', 'placeholder': 'Your name'}),
            'email': forms.EmailInput(attrs={'class': 'contact-input', 'placeholder': 'your@email.com'}),
            'subject': forms.TextInput(attrs={'class': 'contact-input', 'placeholder': 'Subject'}),
            'message': forms.Textarea(attrs={'class': 'contact-input contact-textarea', 'rows': 6, 'placeholder': 'Write your message...'}),
        }


class AdminRequestForm(forms.Form):
    """Ask for a new dashboard administrator to be created.

    This form is only reachable from an authenticated dashboard session (the
    view behind it is ``@login_required``), so every message below is aimed at
    somebody who already has full control of the site. Saying "that username
    is taken" is useful, not an information leak: there is no anonymous path
    to this endpoint to enumerate usernames through.

    The password is confirmed twice because it is being chosen *for someone
    else*. A typo here would be invisible to the requester -- the account only
    appears once an admin accepts it, by which point the mistyped password is
    the only one the new administrator knows.
    """

    username = forms.CharField(
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        widget=forms.TextInput(attrs={
            'class': 'dash-input',
            'placeholder': 'username for the new admin',
            'autocomplete': 'off',
            'autocapitalize': 'none',
            'spellcheck': 'false',
        }),
    )
    # Optional on purpose. The address is the identifier the new administrator
    # will sign in with, but leaving it blank must not break anything: the
    # username keeps working as a fallback and the address can be filled in
    # later from Dashboard -> Security. Declared before the password boxes so
    # the queue form reads username, address, password -- not the reverse.
    email = forms.EmailField(
        required=False,
        widget=forms.EmailInput(attrs={
            'class': 'dash-input',
            'placeholder': 'sign-in email (optional)',
            'autocomplete': 'off',
            'autocapitalize': 'none',
            'spellcheck': 'false',
        }),
    )
    # strip=False matters: CharField strips whitespace by default, which would
    # silently change a password the requester typed with a leading space.
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={
            'class': 'dash-input',
            'placeholder': 'Choose a strong password',
            'autocomplete': 'new-password',
        }),
    )
    password_confirm = forms.CharField(
        label='Confirm password',
        strip=False,
        widget=forms.PasswordInput(attrs={
            'class': 'dash-input',
            'placeholder': 'Type it again',
            'autocomplete': 'new-password',
        }),
    )

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()

        # Matched exactly, the way auth.User itself matches. Both supported
        # backends (SQLite and MongoDB) use case-sensitive string equality and
        # authenticate() looks the account up the same way, so this is the
        # same rule Django already applies to the unique constraint.
        if get_user_model().objects.filter(username=username).exists():
            raise forms.ValidationError(
                'That username already belongs to an account.')

        if AdminRequest.objects.filter(
            username=username, status=AdminRequest.PENDING
        ).exists():
            raise forms.ValidationError(
                'A request for that username is already waiting for a decision.')

        return username

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if not email:
            return ''

        # Two accounts must never share one address: the sign-in backend looks
        # an account up by email first, and an ambiguous match has to be
        # refused rather than guessed (see portfolio/backends.py). Compared
        # with `exact` after lower-casing, never `iexact` -- on MongoDB
        # `iexact` compiles to an unescaped regex, so a "." would match any
        # character.
        if get_user_model().objects.filter(email__exact=email).exists():
            raise forms.ValidationError(
                'That email already belongs to an account.')

        if AdminRequest.objects.filter(
            email__exact=email, status=AdminRequest.PENDING
        ).exists():
            raise forms.ValidationError(
                'A request for that email is already waiting for a decision.')

        return email

    def clean(self):
        cleaned = super().clean()
        username = cleaned.get('username')
        password = cleaned.get('password')
        confirm = cleaned.get('password_confirm')

        if password and confirm and password != confirm:
            raise forms.ValidationError('The two passwords do not match.')

        if password and username:
            # Run the site's own AUTH_PASSWORD_VALIDATORS against a throwaway
            # user so the similarity check can see the chosen username: a
            # password that is just the username spelled out has to be refused
            # here, not the first time the new administrator signs in. The email
            # is passed too, so a password that is just the address spelled out
            # is refused for the same reason.
            validate_password(password, user=get_user_model()(
                username=username, email=cleaned.get('email') or ''))

        return cleaned


class EmailChangeForm(forms.Form):
    """Change the address used to sign in.

    Handed the signed-in user so the check can exclude their own account --
    otherwise saving the address you already have would be reported as a
    collision with somebody else. The exclusion is a Python-side loop rather
    than ``exclude(pk=...)`` because MongoDB's ``exclude()`` on a null or
    newly-assigned key is fiddly and this list is at most a handful of rows.
    """

    email = forms.EmailField(
        widget=forms.EmailInput(attrs={
            'class': 'dash-input',
            'placeholder': 'you@example.com',
            'autocomplete': 'off',
            'autocapitalize': 'none',
            'spellcheck': 'false',
        }),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if not email:
            raise forms.ValidationError('Enter an email address.')

        for other in get_user_model().objects.all():
            # `exact` after lower-casing, never `iexact`: on MongoDB `iexact`
            # becomes an unescaped regex, so a "." would match anything.
            if other.email and other.email.lower() == email:
                if self.user is not None and other.pk == self.user.pk:
                    continue
                raise forms.ValidationError(
                    'That email already belongs to an account.')

        for request in AdminRequest.objects.filter(
                email__exact=email, status=AdminRequest.PENDING):
            raise forms.ValidationError(
                'A request for that email is already waiting for a decision.')

        return email
