from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.generic import RedirectView

from care import views
from care.api import api

urlpatterns = [
    path("", RedirectView.as_view(url="/requests/", permanent=False)),
    path("admin/", admin.site.urls),
    path("api/", api.urls),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="care/login.html"), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("requests/", views.request_list, name="request_list"),
    path("requests/new/", views.request_new, name="request_new"),
    path("requests/<int:pk>/", views.request_detail, name="request_detail"),
    path("requests/<int:pk>/choose/", views.request_choose, name="request_choose"),
    path("requests/<int:pk>/approve/", views.request_approve, name="request_approve"),
    path("requests/<int:pk>/reject/", views.request_reject, name="request_reject"),
    path("rates/", views.rates, name="rates"),
    path("ops/", views.ops_queue, name="ops_queue"),
    path("ops/requests/<int:pk>/", views.ops_request, name="ops_request"),
    path("ops/inbound/<int:pk>/", views.ops_inbound, name="ops_inbound"),
    path("hooks/inbound/email/", views.inbound_email, name="inbound_email"),
    path("hooks/inbound/fax/", views.inbound_fax, name="inbound_fax"),
    path("files/<path:name>", views.stored_file, name="stored_file"),
    path("cron/followups/", views.cron_followups, name="cron_followups"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
