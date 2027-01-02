from django.urls import path
from . import dashboard_views

urlpatterns = [
    path('login/', dashboard_views.dashboard_login, name='dashboard_login'),
    path('logout/', dashboard_views.dashboard_logout, name='dashboard_logout'),
    # Second factor. `verify/` sits OUTSIDE @login_required on purpose: the
    # password has been checked but login() has not run yet, so the browser
    # is still anonymous when it lands here.
    path('verify/', dashboard_views.dashboard_2fa_verify, name='dashboard_2fa_verify'),
    path('security/', dashboard_views.dashboard_security, name='dashboard_security'),
    path('security/setup/', dashboard_views.dashboard_2fa_setup, name='dashboard_2fa_setup'),
    path('security/disable/', dashboard_views.dashboard_2fa_disable, name='dashboard_2fa_disable'),
    # Changing the sign-in identifier. POST-only, authenticated, and kept out
    # of the enrolment gate on purpose: it has to stay reachable even for an
    # account that is being sent to setup, so the gate can never become a
    # dead end.
    path('security/email/', dashboard_views.dashboard_set_email, name='dashboard_set_email'),
    path('', dashboard_views.dashboard_index, name='dashboard_index'),
    path('projects/', dashboard_views.project_list, name='dashboard_project_list'),
    path('projects/new/', dashboard_views.project_create, name='dashboard_project_create'),
    # pk is <str>, not <int>: SQLite uses integer primary keys but MongoDB uses
    # 24-character hex ObjectIds, and <int:pk> cannot reverse an ObjectId --
    # which raised NoReverseMatch (500) on every list page.
    path('projects/<str:pk>/edit/', dashboard_views.project_edit, name='dashboard_project_edit'),
    path('projects/<str:pk>/delete/', dashboard_views.project_delete, name='dashboard_project_delete'),
    path('blog/', dashboard_views.blog_list, name='dashboard_blog_list'),
    path('blog/new/', dashboard_views.blog_create, name='dashboard_blog_create'),
    path('blog/<str:pk>/edit/', dashboard_views.blog_edit, name='dashboard_blog_edit'),
    path('blog/<str:pk>/delete/', dashboard_views.blog_delete, name='dashboard_blog_delete'),
    path('messages/', dashboard_views.message_list, name='dashboard_message_list'),
    path('messages/<str:pk>/read/', dashboard_views.message_toggle_read, name='dashboard_message_read'),
    path('messages/<str:pk>/delete/', dashboard_views.message_delete, name='dashboard_message_delete'),
    # Admin registration queue. Accept/reject are POST-only inside the view:
    # a GET must never be able to mint an account, and a link preview or an
    # <img> tag is a GET.
    path('admins/', dashboard_views.dashboard_admins, name='dashboard_admins'),
    path('admins/<str:pk>/accept/', dashboard_views.dashboard_admin_accept, name='dashboard_admin_accept'),
    path('admins/<str:pk>/reject/', dashboard_views.dashboard_admin_reject, name='dashboard_admin_reject'),
]
