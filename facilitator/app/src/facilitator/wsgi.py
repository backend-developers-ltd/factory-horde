import os

from django.core.wsgi import get_wsgi_application

from facilitator.otel import instrument_before_fork

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "facilitator.settings")

instrument_before_fork()

application = get_wsgi_application()
