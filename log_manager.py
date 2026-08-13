import os
import logging
import logging.config
import structlog
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from enum import Enum


def event_to_str(logger, method_name, event_dict):
    """
    Helper processor to convert Enum members in an event to their string values.
    """
    event = event_dict.get("event")
    if isinstance(event, Enum):
        event_dict["event"] = event.value
    return event_dict

class DepthFilter:
    """
    Filters log records based on a 'depth' key in the event dictionary.
    """
    def __init__(self, level_state: int):
        self.level_state = level_state

    def __call__(self, logger, method_name, event_dict):
        log_depth = event_dict.get("depth", 0)
        if log_depth > self.level_state:
            raise structlog.DropEvent
        return event_dict

def drop_console_spillover(logger, name, event_dict):
    """
    A processor to remove keys that are not needed in the console output.
    """
    event_dict.pop("pathname", None)
    event_dict.pop("lineno", None)
    event_dict.pop("file_hash", None)
    return event_dict

def add_process_and_thread_info(logger, method_name, event_dict):
    """
    Adds process and thread identifiers to the event dictionary.
    """
    event_dict['process'] = os.getpid()
    event_dict['thread_name'] = threading.current_thread().name
    return event_dict


def configure_logging(log_dir: str, session_id: str, log_level: int = logging.INFO, level_state: int = 1):
    """Configure structlog with console, file, and JSON outputs."""
    logging_dir = Path(log_dir)
    logging_dir.mkdir(parents=True, exist_ok=True)
    
    depth_filter = DepthFilter(level_state=level_state)

    shared_processors = [
        structlog.contextvars.merge_contextvars,
        add_process_and_thread_info,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        event_to_str,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.CallsiteParameterAdder({
            structlog.processors.CallsiteParameter.PATHNAME,
            structlog.processors.CallsiteParameter.LINENO,
        }),
    ]

    pre_chain = [
        *shared_processors,
        structlog.stdlib.ExtraAdder(),
    ]

    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "console_formatter": {
                "()": structlog.stdlib.ProcessorFormatter,
                "foreign_pre_chain": pre_chain,
                "processors": [
                    drop_console_spillover,
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.dev.ConsoleRenderer(
                        colors=True,
                        exception_formatter=structlog.dev.rich_traceback,
                    ),
                ],
            },
            "file_formatter": {
                "()": structlog.stdlib.ProcessorFormatter,
                "foreign_pre_chain": pre_chain,
                "processors": [
                    structlog.processors.format_exc_info,
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.dev.ConsoleRenderer(
                        colors=False,
                        exception_formatter=structlog.dev.plain_traceback,
                    ),
                ],
            },
            "json_formatter": {
                "()": structlog.stdlib.ProcessorFormatter,
                "foreign_pre_chain": pre_chain,
                "processors": [
                    structlog.processors.dict_tracebacks,
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.processors.JSONRenderer(),
                ],
            },
        },
        "handlers": {
            "console": {
                "level": log_level,
                "class": "logging.StreamHandler",
                "formatter": "console_formatter",
            },
            "file": {
                "level": log_level,
                "class": "logging.handlers.RotatingFileHandler",
                "filename": logging_dir / f"session-{session_id}.log",
                "maxBytes": 10 * 1024 * 1024, # 10MB
                "backupCount": 5,
                "formatter": "file_formatter",
            },
            "json": {
                "level": log_level,
                "class": "logging.handlers.RotatingFileHandler",
                "filename": logging_dir / f"session-{session_id}.jsonl",
                "maxBytes": 10 * 1024 * 1024, # 10MB
                "backupCount": 5,
                "formatter": "json_formatter",
            },
        },
        "loggers": {
            "": {
                "handlers": ["console", "file", "json"],
                "level": log_level,
                "propagate": True,
            },
        }
    })

    # Configure structlog
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared_processors,
            depth_filter,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )