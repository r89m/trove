"""Settings for Trove, a household storage manager. Everything deployment-specific comes from the environment."""
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).lower() in ("1", "true", "yes", "on")


DEBUG = env_bool("DEBUG", False)
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key" if DEBUG else "")
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY must be set when DEBUG is off")

# The address people (and QR codes) use to reach the app, e.g. https://trove.example.com
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:4200").rstrip("/")

ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "*").split(",") if h]
# Further addresses the app is also reached at, comma-separated, e.g. a local dev proxy's (see
# docker-compose.dev.yml). Sign-in and the MCP endpoint's Origin check accept them besides PUBLIC_URL.
EXTRA_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("EXTRA_ORIGINS", "").split(",") if o.strip()]
CSRF_TRUSTED_ORIGINS = [PUBLIC_URL, *EXTRA_ORIGINS]

# Legacy shared bearer token for the read-only MCP server at /api/mcp (inventory/mcp.py), accepted
# besides users' personal tokens. Unset, and with no personal tokens either: no endpoint.
MCP_TOKEN = os.environ.get("MCP_TOKEN", "").strip()
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Cookies are https-only when PUBLIC_URL is https. SECURE_COOKIES overrides that, for a local copy that
# keeps the server's https PUBLIC_URL but is reached some other way (plain http, or a dev proxy's https).
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = env_bool("SECURE_COOKIES", PUBLIC_URL.startswith("https://"))
SESSION_COOKIE_AGE = 60 * 60 * 24 * 90

# Names Angular's HttpClient looks for by default, so the SPA needs no CSRF code.
CSRF_COOKIE_NAME = "XSRF-TOKEN"
CSRF_HEADER_NAME = "HTTP_X_XSRF_TOKEN"

DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
MEDIA_ROOT = DATA_DIR / "media"
# When set, nginx serves protected files itself after Django has authorised the request.
X_ACCEL_PREFIX = os.environ.get("X_ACCEL_PREFIX", "")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "ninja",
    "inventory",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "init_command": "PRAGMA journal_mode=WAL;"},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = os.environ.get("TZ", "Europe/London")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", BASE_DIR / "staticfiles"))
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 30 * 1024 * 1024

# Search by meaning uses a small local model (see inventory/search.py). The Docker image downloads
# it at build time into SEARCH_MODEL_DIR; without it, search is keyword-only. Tests never load it.
TESTING = sys.argv[1:2] == ["test"]
SEARCH_EMBEDDER = os.environ.get("SEARCH_EMBEDDER", "" if TESTING else "inventory.search.FastEmbedEmbedder")
SEARCH_MODEL = os.environ.get("SEARCH_MODEL", "BAAI/bge-small-en-v1.5")
SEARCH_MODEL_DIR = os.environ.get("SEARCH_MODEL_DIR", str(BASE_DIR / "models"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"inventory": {"handlers": ["console"], "level": "WARNING" if TESTING else "INFO"}},
}
