import os

from celery import Celery
from celery.signals import celeryd_init

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("revio")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@celeryd_init.connect
def require_broker(**kwargs):
    # Celery would otherwise fall back to a RabbitMQ server that Revio does not use.
    from django.conf import settings
    if not settings.CELERY_BROKER_URL:
        raise SystemExit("Set REDIS_URL or CELERY_BROKER_URL in .env before starting the worker.")
