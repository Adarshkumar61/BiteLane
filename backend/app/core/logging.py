import logging
import sys

from app.core.config import Settings


class StructuredFormatter(logging.Formatter):
    """Compact, grep-friendly log lines with consistent fields."""

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        extra = []
        for key in ("request_id", "path", "method", "status_code"):
            value = getattr(record, key, None)
            if value is not None:
                extra.append(f"{key}={value}")
        if extra:
            return f"{message} {' '.join(extra)}"
        return message


def configure_logging(settings: Settings) -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        StructuredFormatter(
            fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    logging.getLogger("uvicorn.access").setLevel(level)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
