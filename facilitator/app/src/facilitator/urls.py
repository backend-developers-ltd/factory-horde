from django.conf import settings
from django.contrib.admin.sites import site
from django.http import HttpResponse
from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from .api.views import private_link
from .builds.sites import site_file
from .core.metrics import metrics_view
from .core.security_txt import security_txt
from .core.spa import spa_index

urlpatterns = [
    path("alive/", lambda _: HttpResponse(b"ok")),
    path(".well-known/security.txt", security_txt),
    path("admin/", site.urls),
    re_path(r"^api/(?P<version>v0)/", include("facilitator.api.urls")),
    re_path(r"^api/(?P<version>v0)/schema/$", SpectacularAPIView.as_view(), name="schema"),
    re_path(r"^api/(?P<version>v0)/schema/swagger-ui/$", SpectacularSwaggerView.as_view(url_name="schema")),
    re_path(r"^api/auth/", include("rest_framework.urls", namespace="rest_framework")),
    path("metrics", metrics_view, name="prometheus-django-metrics"),
    re_path(r"^site/(?P<ticket>[^/]+)/(?P<path>.*)$", site_file, name="site"),
    re_path(r"^p/(?P<token>[^/]+)/?$", private_link, name="private-link"),
    # the web client's own routes: the subnet dashboard, the wizard and a build's share page
    path("", spa_index, name="spa-index"),
    re_path(r"^try/?$", spa_index, name="spa-wizard"),
    re_path(r"^b/[\w-]+/?$", spa_index, name="spa-shared-build"),
    path("", include("django.contrib.auth.urls")),
]


if settings.DEBUG_TOOLBAR:
    urlpatterns += [
        path("__debug__/", include("debug_toolbar.urls")),
    ]
