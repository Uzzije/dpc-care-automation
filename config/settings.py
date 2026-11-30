"""Settings for the DPC appointment-request MVP.

Configuration comes from environment variables so the same code runs locally
(SQLite) and in production (Postgres via DATABASE_URL).
"""
import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "care",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "care.audit.AuditMiddleware",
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
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}", conn_max_age=600
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/requests/"

# Patient data: short sessions, secure cookies outside local development.
SESSION_COOKIE_AGE = 60 * 60 * 8
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# How long a provider has to reply before the team is asked to call (hours).
FOLLOW_UP_AFTER_HOURS = int(os.environ.get("FOLLOW_UP_AFTER_HOURS", "24"))

# ---------- Outbound messages ----------
CHANNEL_BACKENDS = {
    "email": os.environ.get("EMAIL_CHANNEL_BACKEND", "care.channels.EmailBackend"),
    "fax": os.environ.get("FAX_CHANNEL_BACKEND", "care.channels.ConsoleFaxBackend"),
    "sms": os.environ.get("SMS_CHANNEL_BACKEND", "care.channels.ConsoleSmsBackend"),
}
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "requests@localhost")

# Replies go to req-<id>-<token>@INBOUND_EMAIL_DOMAIN; your provider's inbound
# parse posts them to /hooks/inbound/email/ signed with INBOUND_WEBHOOK_SECRET.
INBOUND_EMAIL_DOMAIN = os.environ.get("INBOUND_EMAIL_DOMAIN", "")
INBOUND_WEBHOOK_SECRET = os.environ.get("INBOUND_WEBHOOK_SECRET", "")

# Send one automatic reminder email when a provider hasn't replied.
AUTO_FOLLOW_UP = os.environ.get("AUTO_FOLLOW_UP", "0") == "1"

# ---------- AI agent ----------
# e.g. LLM_MODEL=anthropic:claude-sonnet-5-5 with ANTHROPIC_API_KEY set. Blank turns the agent off.
LLM_MODEL = os.environ.get("LLM_MODEL", "")
# Provider replies contain patient data. Only allow the agent to read them once
# the model provider has signed a BAA with you.
LLM_PHI_ALLOWED = os.environ.get("LLM_PHI_ALLOWED", "0") == "1"
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
