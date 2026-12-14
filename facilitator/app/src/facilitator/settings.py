"""
Django settings for facilitator project.
"""

import inspect
import logging
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any

import environ
import structlog
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from django.utils.log import CallbackFilter
from kombu import Queue
from structlog_sentry import SentryProcessor

from facilitator.envfile import load_env_file
from facilitator.otel import add_otel_context_to_structlog, add_otel_resource_to_structlog

root = environ.Path(__file__) - 2

env = environ.Env(DEBUG=(bool, False))

# .env file contents are not passed to docker image during build stage;
# this results in errors if you require some env var to be set, as if in "env('MYVAR')" -
# obviously it's not set during build stage, but you don't care and want to ignore that.
# To mitigate this, we set ENV_FILL_MISSING_VALUES=1 during build phase, and it activates
# monkey-patching of "environ" module, so that all unset variables get some default value
# and the library does not complain anymore
if env.bool("ENV_FILL_MISSING_VALUES", default=False):

    def patch(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if kwargs.get("default") is env.NOTSET:
                kwargs["default"] = {
                    bool: False,
                    int: 0,
                    float: 0.0,
                }.get(kwargs.get("cast"), None)

            return fn(*args, **kwargs)

        return wrapped

    for name, method in inspect.getmembers(env, predicate=inspect.ismethod):
        setattr(env, name, patch(method))

load_env_file()

ENV = env("ENV")

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env("SECRET_KEY")

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env("DEBUG")

ALLOWED_HOSTS = ["*"]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

INSTALLED_APPS = [
    "django_prometheus",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_extensions",
    "django_probes",
    "django_structlog",
    "csp",
    "constance",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "facilitator.core",
    "facilitator.factory",
    "facilitator.payments",
    "facilitator.projects",
    "facilitator.builds",
    "facilitator.chain",
    "facilitator.scores",
]

PROMETHEUS_EXPORT_MIGRATIONS = env.bool("PROMETHEUS_EXPORT_MIGRATIONS")
PROMETHEUS_LATENCY_BUCKETS = (
    0.008,
    0.016,
    0.032,
    0.062,
    0.125,
    0.25,
    0.5,
    1.0,
    2.0,
    4.0,
    8.0,
    16.0,
    32.0,
    64.0,
    float("inf"),
)

MIDDLEWARE = [
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "facilitator.core.middleware.ClientIPMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "csp.middleware.CSPMiddleware",
    # answers 304 to polling clients whose copy of a response is still current
    "django.middleware.http.ConditionalGetMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_structlog.middlewares.RequestMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]


if DEBUG_TOOLBAR := env.bool("DEBUG_TOOLBAR"):
    DEBUG_TOOLBAR_CONFIG = {"SHOW_TOOLBAR_CALLBACK": lambda _request: True}
    INSTALLED_APPS.append("debug_toolbar")
    MIDDLEWARE = ["debug_toolbar.middleware.DebugToolbarMiddleware"] + MIDDLEWARE

if CORS_ENABLED := env.bool("CORS_ENABLED"):
    INSTALLED_APPS.append("corsheaders")
    MIDDLEWARE = ["corsheaders.middleware.CorsMiddleware"] + MIDDLEWARE
    CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
    CORS_ALLOWED_ORIGIN_REGEXES = env.list("CORS_ALLOWED_ORIGIN_REGEXES", default=[])
    CORS_ALLOW_ALL_ORIGINS = env.bool("CORS_ALLOW_ALL_ORIGINS")

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# django-structlog logs the request IP via its django-ipware dependency; read only REMOTE_ADDR
# so clients cannot spoof the logged IP with forwarding headers
IPWARE_META_PRECEDENCE_ORDER = ("REMOTE_ADDR",)


def _csp_policy(prefix: str, *, default_src: tuple[str, ...] | None = None) -> dict[str, Any]:
    directives: dict[str, tuple[str, ...] | str | bool | None] = {}
    for directive in (
        "default-src",
        "script-src",
        "script-src-attr",
        "script-src-elem",
        "img-src",
        "object-src",
        "media-src",
        "frame-src",
        "font-src",
        "connect-src",
        "style-src",
        "style-src-attr",
        "style-src-elem",
        "base-uri",
        "frame-ancestors",
        "form-action",
        "sandbox",
        "manifest-src",
        "worker-src",
        "require-trusted-types-for",
        "trusted-types",
    ):
        env_name = prefix + directive.upper().replace("-", "_")
        sources = env.tuple(env_name, cast=str.strip, default=())
        # django-csp serializes empty tuples as bare directives. None also
        # suppresses django-csp's implicit default-src for partial policies.
        directives[directive] = tuple(filter(None, sources)) or None

    directives["default-src"] = directives["default-src"] or default_src
    directives["report-uri"] = env.str(f"{prefix}REPORT_URI", default="").strip() or None
    directives["report-to"] = env.str(f"{prefix}REPORT_TO", default="").strip() or None
    directives["upgrade-insecure-requests"] = env.bool(f"{prefix}UPGRADE_INSECURE_REQUESTS", default=False)

    if not any(directives.values()):
        return {}

    return {
        "EXCLUDE_URL_PREFIXES": env.tuple(f"{prefix}EXCLUDE_URL_PREFIXES", default=()),
        "DIRECTIVES": directives,
    }


CONTENT_SECURITY_POLICY = _csp_policy("CSP_", default_src=("'none'",))
CONTENT_SECURITY_POLICY_REPORT_ONLY = _csp_policy("CSP_REPORT_ONLY_")

ROOT_URLCONF = "facilitator.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [root("facilitator/templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "facilitator.wsgi.application"

DATABASES = {}
if env("DATABASE_POOL_URL"):  # DB transaction-based connection pool, such as one provided PgBouncer
    DATABASES["default"] = {
        **env.db_url("DATABASE_POOL_URL"),
        "DISABLE_SERVER_SIDE_CURSORS": True,  # prevents random cursor errors with transaction-based connection pool
    }
elif env("DATABASE_URL"):
    DATABASES["default"] = env.db_url("DATABASE_URL")

if DATABASES:
    # keep connections open between requests, checking that one still works before reusing it
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("DATABASE_CONN_MAX_AGE", default=60)
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

REST_FRAMEWORK = {
    "DEFAULT_VERSIONING_CLASS": "rest_framework.versioning.URLPathVersioning",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.BasicAuthentication",
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework.authentication.TokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAdminUser",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "10/m",
        "user": "100/m",
        "brief": env.str("API_THROTTLE_BRIEF", default="120/minute"),
        "project_create": env.str("API_THROTTLE_PROJECT_CREATE", default="20/hour"),
        "factory_turns": env.str("API_THROTTLE_FACTORY_TURNS", default="30/hour"),
        "build_start": env.str("API_THROTTLE_BUILD_START", default="10/hour"),
    },
    # ClientIPMiddleware already sets REMOTE_ADDR for proxied requests.
    "NUM_PROXIES": 0,
    "DEFAULT_PAGINATION_CLASS": "facilitator.api.pagination.CursorPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "facilitator.api.exceptions.exception_handler",
}
SPECTACULAR_SETTINGS = {
    "SERVE_PERMISSIONS": [
        "rest_framework.permissions.IsAdminUser",
    ],
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
}

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = "/static/"
STATIC_ROOT = "/var/static"
MEDIA_URL = "/media/"
MEDIA_ROOT = env("MEDIA_ROOT")

# The single-page web client built by `npm run build` in facilitator/frontend; its assets are
# published as static files and its index.html is served for the client's routes.
FRONTEND_DIST_DIR = Path(root(env.str("FRONTEND_DIST_DIR", default="../../frontend/dist")))
STATICFILES_DIRS = [FRONTEND_DIST_DIR]
# the chain this facilitator follows: mainnet, refinery or empty. Set, the facilitator reads the chain through Pylon,
# chooses the factory it uses from it and shows it in the web client's header; empty, it names no factory to the
# runner and shows no badge.
CHAIN = env.str("CHAIN", default="")
# the subnet and the mechanism whose incentive ranks its factories
CHAIN_NETUID = env.int("CHAIN_NETUID") if env.str("CHAIN_NETUID", default="") else None
CHAIN_MECHANISM_ID = env.int("CHAIN_MECHANISM_ID", default=0)
# the Pylon service that reads the chain, and its open-access token
CHAIN_PYLON_URL = env.str("CHAIN_PYLON_URL", default="")
CHAIN_PYLON_TOKEN = env.str("CHAIN_PYLON_TOKEN", default="")
CHAIN_SYNC_INTERVAL = timedelta(seconds=env.int("CHAIN_SYNC_INTERVAL", default=120))
# the one validator whose score reports the facilitator accepts and shows on its subnet dashboard, and the secret it
# sends them with, its own SCORE_REPORT_TOKEN; both empty, no validator reports
SCORE_REPORT_VALIDATOR_HOTKEY = env.str("SCORE_REPORT_VALIDATOR_HOTKEY", default="")
SCORE_REPORT_TOKEN = env.str("SCORE_REPORT_TOKEN", default="")

# Projects live in the visitor's session, so the cookie age is how long an unpaid draft is kept after the
# visitor last used it.
SESSION_COOKIE_AGE = int(timedelta(days=30).total_seconds())

FACTORY_RUNNER_URL = env.str("FACTORY_RUNNER_URL")
FACTORY_RUNNER_TOKEN = env.str("FACTORY_RUNNER_TOKEN", default="")
# the longest wait for an interview turn's reply after sending it; at least the runner's RUNNER_TURN_SECONDS. The task
# that waits gets time limits derived from it (projects/tasks.py), not CELERY_TASK_TIME_LIMIT.
FACTORY_TURN_TIMEOUT = timedelta(seconds=env.int("FACTORY_TURN_TIMEOUT", default=440))
FACTORY_TURN_POLL_INTERVAL = timedelta(seconds=env.float("FACTORY_TURN_POLL_INTERVAL", default=2))
if FACTORY_TURN_POLL_INTERVAL <= timedelta(0):
    raise ImproperlyConfigured(
        f"FACTORY_TURN_POLL_INTERVAL must be greater than 0 seconds; got {FACTORY_TURN_POLL_INTERVAL.total_seconds():g}"
    )
FACTORY_TURN_QUEUE_TIMEOUT = timedelta(seconds=env.int("FACTORY_TURN_QUEUE_TIMEOUT", default=900))
FACTORY_REQUEST_TIMEOUT = timedelta(seconds=env.int("FACTORY_REQUEST_TIMEOUT", default=30))
FACTORY_START_TIMEOUT = timedelta(seconds=env.int("FACTORY_START_TIMEOUT", default=10))
FACTORY_ARCHIVE_MAX_BYTES = env.int("FACTORY_ARCHIVE_MAX_BYTES", default=200_000_000)
FACTORY_ARCHIVE_TIMEOUT = timedelta(seconds=env.int("FACTORY_ARCHIVE_TIMEOUT", default=900))
FACTORY_MAX_PENDING_TURNS = env.int("FACTORY_MAX_PENDING_TURNS", default=50)

PAYMENT_METHODS = env.list("PAYMENT_METHODS", default=["byok"])
FREE_BUILD_API_KEY = env.str("FREE_BUILD_API_KEY", default="")

BUILD_ARCHIVE_ROOT = Path(root(env.str("BUILD_ARCHIVE_ROOT", default="build-archives")))
BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX = env.str("BUILD_ARCHIVE_ACCEL_REDIRECT_PREFIX", default="")
BUILD_SYNC_INTERVAL = timedelta(seconds=env.int("BUILD_SYNC_INTERVAL", default=10))
BUILD_STATUS_STALE_AFTER = timedelta(seconds=env.int("BUILD_STATUS_STALE_AFTER", default=60))
# how long an address of a build's site, handed to its owner, keeps working
SITE_ADDRESS_MAX_AGE = timedelta(seconds=env.int("SITE_ADDRESS_MAX_AGE", default=3600))
# largest file of a build's site that is served, uncompressed
SITE_FILE_MAX_BYTES = env.int("SITE_FILE_MAX_BYTES", default=50_000_000)

# Security
# redirect HTTP to HTTPS
if env.bool("HTTPS_REDIRECT") and not DEBUG:
    SECURE_SSL_REDIRECT = True
    # Health checks reach the app over plain HTTP: the socket probe and the AWS load balancer,
    # which cannot send X-Forwarded-Proto. Redirecting them would hide whether the app is up.
    SECURE_REDIRECT_EXEMPT = [r"^alive/$"]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
else:
    SECURE_SSL_REDIRECT = False


def _parse_security_txt_expires(value: str) -> datetime | None:
    if not value:
        return None
    try:
        expires = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ImproperlyConfigured(
            f"SECURITY_TXT_EXPIRES must be an ISO 8601 date, e.g. 2027-10-01, got {value!r}"
        ) from exc
    return expires if expires.tzinfo else expires.replace(tzinfo=UTC)


SECURITY_TXT_CONTACTS = env.list("SECURITY_TXT_CONTACTS", default=[])
SECURITY_TXT_EXPIRES = _parse_security_txt_expires(env("SECURITY_TXT_EXPIRES", default=""))


REDIS_HOST = env("REDIS_HOST", default="redis")
REDIS_PORT = env.int("REDIS_PORT", default=6379)
REDIS_URL = f"redis://{REDIS_HOST}:{REDIS_PORT}"
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("CACHE_URL", default=f"{REDIS_URL}/2"),
    },
}

CONSTANCE_BACKEND = "constance.backends.database.DatabaseBackend"
CONSTANCE_CONFIG: dict[str, tuple[Any, str, type]] = {
    # "PARAMETER": (default-value, "Help text", type),
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL")
CELERY_RESULT_BACKEND = env("CELERY_BROKER_URL")  # store results in Redis
CELERY_RESULT_EXPIRES = int(timedelta(days=1).total_seconds())  # time until task result deletion
CELERY_TASK_COMPRESSION = "gzip"
CELERY_BEAT_SCHEDULE = {
    "sync_active_builds": {
        "task": "facilitator.builds.tasks.sync_active_builds",
        "schedule": BUILD_SYNC_INTERVAL,
        # a run left in the queue for a whole interval is superseded by the next one
        "options": {"expires": BUILD_SYNC_INTERVAL.total_seconds()},
    },
    "fail_stalled_turns": {
        "task": "facilitator.projects.tasks.fail_stalled_turns",
        "schedule": timedelta(minutes=1),
        "options": {"expires": timedelta(minutes=1).total_seconds()},
    },
    "delete_abandoned_drafts": {
        "task": "facilitator.projects.tasks.delete_abandoned_drafts",
        "schedule": crontab(minute=30, hour=3),
    },
}
if CHAIN:
    CELERY_BEAT_SCHEDULE["sync_chain"] = {
        "task": "facilitator.chain.tasks.sync_chain",
        "schedule": CHAIN_SYNC_INTERVAL,
        "options": {"expires": CHAIN_SYNC_INTERVAL.total_seconds()},
    }
CELERY_TASK_CREATE_MISSING_QUEUES = False
# `interview` holds the long factory turns and is consumed by a thread-pool worker; `worker` holds the
# other slow factory requests (archive downloads, forgotten conversations, chain syncs, which get factory images
# ready); `celery` holds quick housekeeping.
CELERY_TASK_QUEUES = (Queue("celery"), Queue("worker"), Queue("interview"), Queue("dead_letter"))
CELERY_TASK_DEFAULT_EXCHANGE = "celery"
CELERY_TASK_DEFAULT_ROUTING_KEY = "celery"
CELERY_TASK_ANNOTATIONS = {"*": {"acks_late": True, "reject_on_worker_lost": True}}
CELERY_TASK_ROUTES = {
    "facilitator.projects.tasks.request_factory_reply": {"queue": "interview"},
    "facilitator.projects.tasks.forget_factory_conversation": {"queue": "worker"},
    "facilitator.builds.tasks.fetch_build_archive": {"queue": "worker"},
    "facilitator.chain.tasks.sync_chain": {"queue": "worker"},
    "*": {"queue": "celery"},
}
CELERY_TASK_TIME_LIMIT = int(timedelta(minutes=5).total_seconds())
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER")
CELERY_WORKER_SEND_TASK_EVENTS = True
CELERY_TASK_SEND_SENT_EVENT = True
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_WORKER_PREFETCH_MULTIPLIER = env.int("CELERY_WORKER_PREFETCH_MULTIPLIER")
CELERY_BROKER_POOL_LIMIT = env.int("CELERY_BROKER_POOL_LIMIT")

DJANGO_STRUCTLOG_CELERY_ENABLED = True

EMAIL_BACKEND = env("EMAIL_BACKEND")
EMAIL_FILE_PATH = env("EMAIL_FILE_PATH")
EMAIL_HOST = env("EMAIL_HOST")
EMAIL_PORT = env.int("EMAIL_PORT")
EMAIL_HOST_USER = env("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL")


class StructlogEnvProcessor:
    """Add env vars to structlog event dict, so that they become part of all log messages."""

    def __init__(self, vars: list[str]):
        self.env_data = {var.lower(): value for var in vars if (value := env(var, default=None))}

    def __call__(self, logger, method_name, event_dict):
        return event_dict | self.env_data


LOGGING_ENV_VARS_PROCESSOR = StructlogEnvProcessor(vars=["INSTANCE_ID_SUBST"])

LOGGING_CALLSITE_PARAMETERS_PROCESSOR = structlog.processors.CallsiteParameterAdder(
    [
        structlog.processors.CallsiteParameter.PATHNAME,
        structlog.processors.CallsiteParameter.FUNC_NAME,
        structlog.processors.CallsiteParameter.LINENO,
    ]
)

SENTRY_DSN = env("SENTRY_DSN")

LOGGING_SENTRY_PROCESSOR = SentryProcessor(
    active=bool(SENTRY_DSN),
    level=logging.INFO,
    event_level=logging.ERROR,
)

LOGGING_FOREIGN_PRE_CHAIN = [
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    LOGGING_ENV_VARS_PROCESSOR,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.processors.format_exc_info,
    LOGGING_CALLSITE_PARAMETERS_PROCESSOR,
    add_otel_resource_to_structlog,
    add_otel_context_to_structlog,
]


def _exclude_pidbox_notifications(record: logging.LogRecord) -> bool:
    return "pidbox received method" not in record.getMessage()


LOG_LEVEL = env.str("LOG_LEVEL", default="DEBUG" if ENV == "backend-dev" else "INFO").strip().upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "console": {
            "()": structlog.stdlib.ProcessorFormatter,
            "processor": structlog.dev.ConsoleRenderer(),
            "foreign_pre_chain": LOGGING_FOREIGN_PRE_CHAIN,
        },
        "json": {
            "()": structlog.stdlib.ProcessorFormatter,
            "processor": structlog.processors.JSONRenderer(),
            "foreign_pre_chain": LOGGING_FOREIGN_PRE_CHAIN,
        },
    },
    "filters": {
        "exclude_pidbox_notifications": {
            # pidbox control messages, e.g. pings from Flower and the `celery status` health check
            "()": CallbackFilter,
            "callback": _exclude_pidbox_notifications,
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "console" if DEBUG else "json",
            "level": LOG_LEVEL,
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        # these loggers inherit the root logger's handler
        **{
            package_name: {
                "level": "INFO",
            }
            for package_name in (
                "django",
                "celery",
                "celery.task",
                "celery.redirected",
                "parso",  # fix spamming DEBUG-level logs in manage.py shell and shell_plus.
            )
        },
        "psycopg.pq": {
            # only logs unavailable libs during psycopg initialization
            "propagate": False,
        },
    },
}

STRUCTLOG_CONFIGURATION: dict[str, Any] = dict(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        LOGGING_ENV_VARS_PROCESSOR,
        LOGGING_CALLSITE_PARAMETERS_PROCESSOR,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
        LOGGING_SENTRY_PROCESSOR,
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        add_otel_resource_to_structlog,
        add_otel_context_to_structlog,
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)
structlog.configure(**STRUCTLOG_CONFIGURATION)


def _drop_structlog_duplicates[Entry](entry: Entry, hint: dict[str, Any]) -> Entry | None:
    """Drop Sentry entries already reported by LOGGING_SENTRY_PROCESSOR.

    structlog events also reach stdlib logging, but with `exc_info` already rendered to a string by
    `format_exc_info`. The Sentry logging integration would report them a second time, without a
    stacktrace and with the whole event dict (timestamp included) as the message, which makes Sentry
    treat every single occurrence as a separate issue. structlog marks such records by setting the
    `_logger` attribute on them.
    """
    record = hint.get("log_record")
    if isinstance(record, logging.LogRecord) and hasattr(record, "_logger"):
        return None
    return entry


# Sentry
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger
    from sentry_sdk.integrations.redis import RedisIntegration

    sentry_sdk.init(  # type: ignore
        dsn=SENTRY_DSN,
        environment=ENV,
        # request bodies and stack frame variables can hold the API keys users pay with
        include_local_variables=False,
        max_request_body_size="never",
        before_send=_drop_structlog_duplicates,
        before_breadcrumb=_drop_structlog_duplicates,
        ignore_errors=[
            KeyboardInterrupt,
            SystemExit,
            BrokenPipeError,
        ],
        integrations=[
            DjangoIntegration(),
            CeleryIntegration(),
            RedisIntegration(),
            LoggingIntegration(
                level=logging.INFO,  # Capture info and above as breadcrumbs
                event_level=logging.ERROR,  # Send error events from log messages
            ),
        ],
    )
    ignore_logger("django.security.DisallowedHost")
    ignore_logger("django_structlog.celery.receivers")
    # DjangoIntegration already captures unhandled request exceptions.
    ignore_logger("django_structlog.middlewares.request")
