from django.apps import AppConfig


class IotConfig(AppConfig):
    default_auto_field = 'django.db.models.AutoField'
    name = 'iot'
    verbose_name = 'إنترنت الأشياء'

    def ready(self):
        from . import signals  # noqa: F401
