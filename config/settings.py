from datetime import timedelta
import sys
from django.core.exceptions import ImproperlyConfigured
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env(DJANGO_DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env("DJANGO_DEBUG")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "users",
    "sources",
    "knowledge",
    "ai",
    "exercises",
    "recalls",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {"default": env.db("DATABASE_URL")}
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
    raise ValueError("DATABASE_URL must use PostgreSQL.")
AUTH_USER_MODEL = "users.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "config.parsers.SafeJSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "exercise_generate": env("AI_EXERCISE_RATE", default="10/hour"),
        "source_create": env("SOURCE_CREATE_RATE", default="30/hour"),
        "source_process": env("AI_PROCESS_RATE", default="10/hour"),
        "register": "5/hour", "login": "10/minute", "refresh": "30/minute", "logout": "30/minute",
    },
    # Exact number of trusted proxies that append to X-Forwarded-For.
    "NUM_PROXIES": env.int("NUM_PROXIES", default=0),
}
if REST_FRAMEWORK["NUM_PROXIES"] < 0:
    raise ImproperlyConfigured("NUM_PROXIES must be zero or greater.")
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=5),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": False,
    "SIGNING_KEY": env("JWT_SIGNING_KEY"),
    "AUTH_HEADER_TYPES": ("Bearer",),
}
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SECURE_SSL_REDIRECT = not DEBUG
# Enable only behind a proxy that replaces any client-supplied X-Forwarded-Proto.
if env.bool("TRUST_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# Private uploads have no public MEDIA_URL or development serving route.
PRIVATE_SOURCE_ROOT = Path(env("PRIVATE_SOURCE_ROOT", default=str(BASE_DIR / "private_uploads")))
SOURCE_MAX_UPLOAD_BYTES = env.int("SOURCE_MAX_UPLOAD_BYTES", default=10 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024

OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
OPENAI_MODEL = env("OPENAI_MODEL", default="")
AI_REQUEST_TIMEOUT = env.float("AI_REQUEST_TIMEOUT", default=30)
AI_MAX_OUTPUT_TOKENS = env.int("AI_MAX_OUTPUT_TOKENS", default=8000)
AI_MAX_RETRIES = env.int("AI_MAX_RETRIES", default=1)
AI_MAX_SOURCE_LENGTH = env.int("AI_MAX_SOURCE_LENGTH", default=30000)
# A stale attempt can be reclaimed by POST /process/. Tokens fence out old workers.
AI_PROCESSING_LEASE_SECONDS = env.int("AI_PROCESSING_LEASE_SECONDS", default=600)
if (AI_REQUEST_TIMEOUT <= 0 or AI_MAX_RETRIES < 0 or AI_MAX_RETRIES > 5
        or AI_MAX_SOURCE_LENGTH < 1 or AI_MAX_OUTPUT_TOKENS < 1
        or AI_PROCESSING_LEASE_SECONDS <= (AI_MAX_RETRIES + 1) * AI_REQUEST_TIMEOUT + 60):
    raise ValueError("Invalid AI limits or processing lease too short for request retry budget.")

EXERCISE_BATCH_SIZE = env.int('EXERCISE_BATCH_SIZE', default=3)
EXERCISE_TYPES = ('multiple_choice', 'flashcard', 'fill_in_blank', 'active_recall')
STRUCTURED_EXERCISES_ENABLED = env.bool('STRUCTURED_EXERCISES_ENABLED', default=True)
EXERCISES_PER_TYPE = env.int('EXERCISES_PER_TYPE', default=1)
if not 1 <= EXERCISE_BATCH_SIZE <= 5 or not 1 <= EXERCISES_PER_TYPE <= 4:
    raise ValueError('Invalid exercise generation limits.')


# A shared cache is mandatory outside development and isolated test runs.
REDIS_URL = env('REDIS_URL', default='')
if REDIS_URL:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': REDIS_URL,
                         'KEY_PREFIX': 'revio'}}
elif DEBUG or 'test' in sys.argv:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
else:
    raise ImproperlyConfigured('REDIS_URL is required in production for shared rate limiting.')

# Background exercise generation. Without a broker, learners can still request it.
CELERY_BROKER_URL = '' if 'test' in sys.argv else env('CELERY_BROKER_URL', default=REDIS_URL)
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_TRANSPORT_OPTIONS = {'socket_connect_timeout': 2, 'socket_timeout': 5}
CELERY_TASK_IGNORE_RESULT = True
# Redeliver a job if its worker dies. Leases and duplicate checks make this safe.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1

SOURCE_USER_MAX_BYTES = env.int('SOURCE_USER_MAX_BYTES', default=100 * 1024 * 1024)
SOURCE_USER_MAX_COUNT = env.int('SOURCE_USER_MAX_COUNT', default=1000)
if SOURCE_USER_MAX_BYTES < 1 or SOURCE_USER_MAX_COUNT < 1:
    raise ImproperlyConfigured('Source quotas must be positive.')

# Practice selection and evaluation are bounded independently of generation.
PRACTICE_DEFAULT_SIZE = env.int('PRACTICE_DEFAULT_SIZE', default=12)
PRACTICE_MAX_SIZE = env.int('PRACTICE_MAX_SIZE', default=50)
PRACTICE_CANDIDATE_LIMIT = env.int('PRACTICE_CANDIDATE_LIMIT', default=1000)
PRACTICE_MAX_ANSWER_LENGTH = env.int('PRACTICE_MAX_ANSWER_LENGTH', default=4000)
PRACTICE_AI_HOURLY_LIMIT = env.int('PRACTICE_AI_HOURLY_LIMIT', default=30)
PRACTICE_MAX_EVALUATION_ATTEMPTS = env.int('PRACTICE_MAX_EVALUATION_ATTEMPTS', default=3)
if not (1 <= PRACTICE_DEFAULT_SIZE <= PRACTICE_MAX_SIZE <= 50
        and PRACTICE_MAX_SIZE <= PRACTICE_CANDIDATE_LIMIT <= 10000
        and 1 <= PRACTICE_MAX_ANSWER_LENGTH <= 16000
        and 1 <= PRACTICE_AI_HOURLY_LIMIT <= 1000
        and 1 <= PRACTICE_MAX_EVALUATION_ATTEMPTS <= 5):
    raise ImproperlyConfigured('Invalid practice limits.')
REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'].update({
    'practice_create':env('PRACTICE_CREATE_RATE',default='30/hour'),
    'practice_answer':env('PRACTICE_ANSWER_RATE',default='120/hour'),
    'practice_read':env('PRACTICE_READ_RATE',default='120/minute'),
})

FSRS_DESIRED_RETENTION = env.float('FSRS_DESIRED_RETENTION', default=0.90)
if not 0 < FSRS_DESIRED_RETENTION < 1:
    raise ImproperlyConfigured('FSRS_DESIRED_RETENTION must be between 0 and 1, exclusively.')
REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'].update({
    'recall_read': env('RECALL_READ_RATE', default='120/minute'),
    'recall_create': env('RECALL_CREATE_RATE', default='30/hour'),
})
