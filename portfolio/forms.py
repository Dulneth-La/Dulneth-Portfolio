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
            # here, not the first time the new administrator signs in.
            validate_password(password, user=get_user_model()(username=username))

        return cleaned
