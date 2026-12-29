import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOGGER = logging.getLogger("rag.chat_trace")
_MAX_LOG_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5


def configure_chat_trace_logging(path: Path | None) -> None:
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False
    for handler in _LOGGER.handlers[:]:
        _LOGGER.removeHandler(handler)
        handler.close()
    if path is None:
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path,
        maxBytes=_MAX_LOG_BYTES,
        backupCount=_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(handler)


def write_chat_trace(trace: dict[str, object]) -> None:
    if _LOGGER.handlers:
        _LOGGER.info("%s", json.dumps(trace, ensure_ascii=False, separators=(",", ":")))
