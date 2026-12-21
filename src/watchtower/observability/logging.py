import json
import logging
from datetime import UTC, datetime

SAFE_FIELDS = {
    "run_id",
    "tenant_id",
    "trace_id",
    "step_index",
    "provider",
    "model",
    "attempt",
    "error_class",
    "status",
    "event_id",
    "delivery_id",
    "duration_s",
    "error_code",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = {name: getattr(record, name) for name in SAFE_FIELDS if hasattr(record, name)}
        return json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": record.levelname.lower(),
                "logger": record.name,
                "event": record.getMessage(),
                **fields,
            },
            separators=(",", ":"),
            sort_keys=True,
        )


logger = logging.getLogger("watchtower.events")
logger.setLevel(logging.INFO)
if not any(isinstance(handler.formatter, JsonFormatter) for handler in logger.handlers):
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
logger.propagate = False


def log_event(event: str, **fields: object) -> None:
    safe = {key: value for key, value in fields.items() if key in SAFE_FIELDS}
    logger.info(event, extra=safe)
