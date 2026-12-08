import os

from facilitator import settings as base_settings
from facilitator.settings import *  # noqa: F403

DEBUG_TOOLBAR = False
INSTALLED_APPS = [app for app in base_settings.INSTALLED_APPS if app != "debug_toolbar"]
MIDDLEWARE = [
    middleware
    for middleware in base_settings.MIDDLEWARE
    if middleware != "debug_toolbar.middleware.DebugToolbarMiddleware"
]

PROMETHEUS_EXPORT_MIGRATIONS = False

# pytest-xdist workers share one Redis; separate prefixes keep their throttles and locks apart
CACHES = {
    "default": {
        **base_settings.CACHES["default"],
        "KEY_PREFIX": os.environ.get("PYTEST_XDIST_WORKER", "main"),
    },
}

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

REST_FRAMEWORK = {
    **base_settings.REST_FRAMEWORK,
    "DEFAULT_THROTTLE_RATES": {
        scope: "10000/minute" for scope in ("anon", "user", "brief", "project_create", "factory_turns", "build_start")
    },
}

FACTORY_RUNNER_URL = "http://factory-runner.invalid"
FACTORY_RUNNER_TOKEN = ""
PAYMENT_METHODS = ["byok"]
FREE_BUILD_API_KEY = ""
BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX = ""
# tests that follow a chain set CHAIN; the Pylon they would read is the `chain` fixture's mock
CHAIN = ""
CHAIN_NETUID = 11
CHAIN_MECHANISM_ID = 0
CHAIN_PYLON_URL = "http://pylon.invalid"
CHAIN_PYLON_TOKEN = "test-open-access-token"
