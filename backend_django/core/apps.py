from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Core"

    def ready(self):
        # Without this, only the worker knows the broker: a job started from a web page would look for
        # RabbitMQ on localhost. set_default() covers every thread, not just the one importing it.
        from celery_app import app

        app.set_default()
