from html import escape

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_safe

FRONTEND_NOT_BUILT = (
    "The web client is not built. Run `npm run build` in facilitator/frontend, "
    "or open the Vite development server instead."
)

# The chains a facilitator can serve; the web client shows the `CHAIN` setting's chain as a badge in its header.
CHAINS = ("mainnet", "refinery")


def validate_chain_setting() -> None:
    """Raise `ImproperlyConfigured` when the `CHAIN` setting names a chain the web client does not know, or a chain
    without the settings needed to follow it."""
    if settings.CHAIN and settings.CHAIN not in CHAINS:
        raise ImproperlyConfigured(f"CHAIN must be empty or one of {', '.join(CHAINS)}; got {settings.CHAIN!r}")
    if settings.CHAIN:
        values = {
            "CHAIN_NETUID": settings.CHAIN_NETUID,
            "CHAIN_PYLON_URL": settings.CHAIN_PYLON_URL,
            "CHAIN_PYLON_TOKEN": settings.CHAIN_PYLON_TOKEN,
        }
        if missing := [name for name, value in values.items() if value is None or value == ""]:
            raise ImproperlyConfigured(f"CHAIN={settings.CHAIN} needs {', '.join(missing)} to be set")


@require_safe
@ensure_csrf_cookie
def spa_index(request: HttpRequest) -> HttpResponse:
    """Serve the web client's entry page, which reads the CSRF cookie set here and the chain named in it."""
    try:
        page = (settings.FRONTEND_DIST_DIR / "index.html").read_bytes()
    except FileNotFoundError:
        return HttpResponse(FRONTEND_NOT_BUILT, status=503, content_type="text/plain; charset=utf-8")
    if settings.CHAIN:
        chain = f'<meta name="facilitator-chain" content="{escape(settings.CHAIN)}" />'
        page = page.replace(b"</head>", chain.encode() + b"</head>", 1)
    return HttpResponse(page, content_type="text/html; charset=utf-8")
