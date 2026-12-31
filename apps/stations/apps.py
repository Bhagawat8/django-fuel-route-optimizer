import logging
import os
import sys
import threading

from django.apps import AppConfig
from django.db import OperationalError, ProgrammingError, close_old_connections

logger = logging.getLogger(__name__)


class StationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.stations"
    verbose_name = "Fuel Stations"

    def ready(self) -> None:
        prog = os.path.basename(sys.argv[0]).lower() if sys.argv else ""
        is_runserver = "runserver" in sys.argv and (
            os.environ.get("RUN_MAIN") == "true" or "--noreload" in sys.argv
        )
        is_asgi_wsgi = any(srv in prog for srv in ("gunicorn", "uvicorn", "waitress", "daphne"))
        if not (is_runserver or is_asgi_wsgi):
            return

        def _warm_cache() -> None:
            try:
                from apps.stations.services import get_station_arrays

                get_station_arrays(include_canada=False)
            except (OperationalError, ProgrammingError) as exc:
                logger.debug("Skipping station cache warmup (DB not ready): %s", exc)
            finally:
                close_old_connections()

        threading.Thread(target=_warm_cache, name="station-cache-warmup", daemon=True).start()
