from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_safe

FRONTEND_NOT_BUILT = (
    "The web client is not built. Run `npm run build` in facilitator/frontend, "
    "or open the Vite development server instead."
)


@require_safe
@ensure_csrf_cookie
def spa_index(request: HttpRequest) -> HttpResponse:
    """Serve the web client's entry page, which reads the CSRF cookie set here."""
    try:
        page = (settings.FRONTEND_DIST_DIR / "index.html").read_bytes()
    except FileNotFoundError:
        return HttpResponse(FRONTEND_NOT_BUILT, status=503, content_type="text/plain; charset=utf-8")
    return HttpResponse(page, content_type="text/html; charset=utf-8")
