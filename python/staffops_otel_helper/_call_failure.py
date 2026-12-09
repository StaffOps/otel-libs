"""The failure record of a Redis or AWS call (ADR-014, contract tasks A52 and A53).

Contrib runs the whole call, retries included, inside ``start_as_current_span``.
The helper's tracers report a failure where the exception leaves it, so a
sampled and an unsampled call write the same record. An ``asyncio`` cancellation
or another ``BaseException`` is no failure, as in ``use_span``.
"""

from __future__ import annotations

import logging
from typing import Callable

from opentelemetry.trace import Span

from staffops_otel_helper._diag import warn_once_per_process
from staffops_otel_helper._failure import (
    _message,
    db_stacktrace,
    emit_exception_record,
    error_type,
    row_value_attributes,
)
from staffops_otel_helper._row_values import rejected_row_value

_log = logging.getLogger("staffops_otel_helper._call_failure")

TEXT_FAILED = "(the error text could not be prepared)"


def contained(kind: str, what: str, error: BaseException) -> None:
    """One warning per process for each ``what`` and error type: never into the call, never the error's text."""
    warn_once_per_process(
        _log, f"{kind}:{what}:{type(error).__name__}",
        "[OtelHelper] a failed %s call was not fully reported: %s (%s).", kind, what, type(error).__name__)


def write_call_record(kind: str, span: Span, exception: BaseException, attributes: Callable[[], dict],
                      clean: Callable[[str], str]) -> None:
    """One ERROR record for ``exception`` in ``span``'s context. Never raises.

    ``clean`` is applied to the text of every exception in the record
    (:mod:`_record_text`); ``attributes`` gives what tells the record apart.
    """
    try:
        type_value = error_type(exception)
        if rejected_row_value(exception) is not None:  # its text can be the value
            message, values = row_value_attributes(exception, type_value)
        else:
            try:
                message = clean(_message(exception))
            except Exception as e:  # noqa: BLE001 - not the raw text: it can hold what clean() removes
                contained(kind, "its log record has no error text", e)
                message = TEXT_FAILED
            values = {"exception.type": type_value, "exception.message": message,
                      "exception.stacktrace": db_stacktrace(exception, clean=clean)}
        try:
            values.update(attributes())
        except Exception as e:  # noqa: BLE001
            contained(kind, "its log record has no attributes", e)
        emit_exception_record(span, message, values)
    except Exception as e:  # noqa: BLE001 - the application gets its own exception
        contained(kind, "its log record is missing", e)
