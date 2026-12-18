from django.apps import AppConfig
import os
import sys


class NewsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "news"
    verbose_name = "TrendHaber Türkiye & Google Trends Otomasyonu"

    def ready(self):
        is_dev_server = "runserver" in sys.argv and os.environ.get("RUN_MAIN") == "true"
        is_prod_autopilot = os.environ.get("ENABLE_AUTOPILOT_WORKER", "false").lower() == "true"
        if is_dev_server or is_prod_autopilot:
            from news.services.auto_scheduler import start_auto_pilot_daemon
            start_auto_pilot_daemon()
