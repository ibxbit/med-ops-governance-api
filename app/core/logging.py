import json
import logging
from datetime import datetime, timezone


def log_event(logger: logging.Logger, event: str, **fields) -> None:
    payload = {
        "event": event,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(fields)
    logger.info(json.dumps(payload, default=str))
