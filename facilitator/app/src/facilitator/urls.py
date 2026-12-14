from django.conf import settings
from django.contrib.admin.sites import site
from django.http import HttpResponse
from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from .api.private_link_views import private_link
from .builds.site_views import site_file, site_root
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
    # a build's site at its temporary address, outside the API and the web client
    re_path(r"^site/(?P<ticket>[^/]*)$", site_root, name="site-root"),
    re_path(r"^site/(?P<ticket>[^/]*)/(?P<path>.*)$", site_file, name="site"),
    # the owner's private link, which makes this browser the project's owner and opens the wizard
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
