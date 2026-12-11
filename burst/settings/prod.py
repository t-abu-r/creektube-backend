"""
Production settings for burst project.
"""

import os
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

from .base import *
import dj_database_url

INSTALLED_APPS = INSTALLED_APPS + ['cloudinary_storage']

STORAGES = {
    "default": {
        "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}
WHITENOISE_USE_FINDERS = True

DEBUG = False

# Refuse to boot production with the throw-away development key.
if SECRET_KEY == 'django-insecure-fallback-key-change-in-production':
    raise ImproperlyConfigured(
        "SECRET_KEY environment variable must be set in production."
    )

frontend_url = os.getenv('FRONTEND_URL', 'https://kreektube.vercel.app').rstrip('/')
FRONTEND_URL = frontend_url
DEFAULT_FRONTEND_ORIGINS = [
    'https://kreektube.vercel.app',
    'https://www.kreektube.vercel.app',
]


def _default_allowed_hosts():
    """Hosts Django may serve when ALLOWED_HOSTS is not supplied.

    We derive them from the configured frontend URL and Vercel's injected
    deployment variables instead of allowing every Host header. Set
    ALLOWED_HOSTS explicitly for custom domains.
    """
    hosts = {'localhost', '127.0.0.1', '[::1]', '.vercel.app'}
    frontend_host = urlparse(frontend_url).hostname if frontend_url else None
    if frontend_host:
        hosts.add(frontend_host)
    for origin in DEFAULT_FRONTEND_ORIGINS:
        host = urlparse(origin).hostname
        if host:
            hosts.add(host)
    for env_key in ('VERCEL_URL', 'VERCEL_PROJECT_PRODUCTION_URL'):
        value = (os.environ.get(env_key) or '').strip()
        if value:
            hosts.add(urlparse(value).hostname or value)
    return sorted(hosts)


ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get('ALLOWED_HOSTS', '').split(',')
    if host.strip()
] or _default_allowed_hosts()

# Production CORS settings
CORS_ALLOWED_ORIGINS = [origin for origin in [
    *DEFAULT_FRONTEND_ORIGINS,
    frontend_url,
    *os.environ.get('ADDITIONAL_CORS_ORIGINS', '').split(','),
] if origin]
# de-dupe while preserving order
_seen = set()
CORS_ALLOWED_ORIGINS = [o for o in CORS_ALLOWED_ORIGINS if not (o in _seen or _seen.add(o))]

CORS_ALLOW_CREDENTIALS = True

# Also allow Vercel preview deployments for this project by default.
# Can be overridden/extended via ADDITIONAL_CORS_ORIGIN_REGEXES env (comma-separated).
_default_origin_regexes = [r'^https://.*\.vercel\.app$']
CORS_ALLOWED_ORIGIN_REGEXES = _default_origin_regexes + [
    regex.strip()
    for regex in os.environ.get('ADDITIONAL_CORS_ORIGIN_REGEXES', '').split(',')
    if regex.strip()
]

CSRF_TRUSTED_ORIGINS = [origin for origin in [
    *DEFAULT_FRONTEND_ORIGINS,
    frontend_url,
    *os.environ.get('ADDITIONAL_CSRF_ORIGINS', '').split(','),
] if origin]
_seen = set()
CSRF_TRUSTED_ORIGINS = [o for o in CSRF_TRUSTED_ORIGINS if not (o in _seen or _seen.add(o))]



# Security settings for production
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True
SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', 'True').lower() == 'true'
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '31536000'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = 'DENY'

# Database - Postgres (Neon) in production
_database_url = os.environ.get('DATABASE_URL', '')
if _database_url and '://' in _database_url:
    DATABASES = {
        'default': dj_database_url.config(
            default=_database_url,
            conn_max_age=600,
            conn_health_checks=True,
        )
    }
else:
    # Build-time fallback — Vercel build has no DATABASE_URL
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'db.sqlite3'),
        }
    }

# Logging
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'ERROR',
    },
}
