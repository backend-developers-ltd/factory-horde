import os

from django.core.asgi import get_asgi_application

from facilitator.otel import instrument_before_fork

# init django before importing urls
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "facilitator.settings")

instrument_before_fork()

http_app = get_asgi_application()


application = http_app
