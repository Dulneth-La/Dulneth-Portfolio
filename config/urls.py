"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    # The Django admin is an extra, largely unneeded attack surface on a
    # site whose real back office is /dashboard/. It is mounted only when
    # explicitly enabled, so a default deploy has no /admin/ login page to
    # probe, no admin-specific endpoints, and no chance of an admin session
    # being the weak link. Set ENABLE_ADMIN=true in the environment to bring
    # it back for local model work.
    *(
        [path('admin/', admin.site.urls)]
        if settings.ENABLE_ADMIN
        else []
    ),
    path('dashboard/', include('portfolio.dashboard_urls')),
    path('', include('portfolio.urls')),
]
