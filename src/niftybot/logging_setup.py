"""Structured logging (structlog, JSON in production). Redacts secret-like keys."""

from __future__ import annotations

import logging
import re

import structlog

_REDACT_KEYS = {"totp", "pin", "password", "api_key", "api_secret", "token", "secret"}
_SIX_DIGITS = re.compile(r"\b\d{6}\b")


def _redact(_logger, _name, event_dict):
    for k in list(event_dict):
        if k.lower() in _REDACT_KEYS:
            event_dict[k] = "****"
    ev = event_dict.get("event")
    if isinstance(ev, str):
        event_dict["event"] = _SIX_DIGITS.sub("******", ev)
    return event_dict


def configure(json: bool = False, level: int = logging.INFO) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact,
            structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str = "niftybot"):
    return structlog.get_logger(name)
