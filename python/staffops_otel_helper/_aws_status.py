"""AWS SDK (botocore) span rules for ``ext.aws`` (contract task A27, 2026-11-03).

The DB error rule of A25/A26 extended to AWS clients (contract design D1 "AWS
error status"): a failed botocore span keeps the ERROR status code and drops
its description (contrib botocore 0.63b0–0.67b1 sets ``span.set_status(
StatusCode.ERROR, str(error))``, ``__init__.py`` ``_patched_api_call``; an AWS
error message can quote request values, e.g. a DynamoDB
``ValidationException``). ``error.type`` is the AWS error code
(``ClientError.response["Error"]["Code"]``: ``NoSuchKey``, ``AccessDenied``)
when it matches :data:`AWS_ERROR_CODE`; else the query-compatible
``Error.QueryErrorCode`` (SQS ``QueueDoesNotExist`` when ``Code`` is
``AWS.SimpleQueueService.NonExistentQueue``), else the modeled exception
class botocore raises (``client.exceptions.QueueDoesNotExist``; the Query
protocol of older botocore has no ``QueryErrorCode``); an all-digit ``Code`` (a
body-less error: S3 ``HeadObject`` 404) gives the HTTP reason phrase without
spaces (:data:`STATUS_CODES`, Go's ``http.StatusText`` values: ``NotFound``,
``Forbidden``, ``ServiceUnavailable``); else ``_OTHER``. An error without an AWS
error at all (a transport error: ``EndpointConnectionError``) gives its class
name when that matches. Every ``error.type`` write goes through
:func:`aws_error_type` (contrib's Bedrock extension writes the class name; that
write is dropped). Not covered: aiobotocore (``AioBotocoreInstrumentor``), which
the helper does not instrument. The
same rule in Go ``ext/otelaws`` and Node ``@staffops/otel-helper-aws``.

``aws.dynamodb.item_collection_metrics`` is never recorded: it holds
``ItemCollectionKey``, the partition-key value of the written item (contrib
``extensions/dynamodb.py`` ``_RES_ITEM_COL_METRICS``). An SNS phone number is
already redacted by contrib (``extensions/sns.py``: ``phone_number:**``).

ADR-014 (A53, contract design D16, amendment of 2026-12-08): the ``exception``
event keeps ``exception.type`` only, and one ERROR record per failed call
(:mod:`_call_failure`), retries included, sampled or not, has the text without
credentials, signatures and signed URL parameters (:func:`safe_aws_text`), the
stack trace and :func:`aws_record_attributes`. A Bedrock stream that fails
while it is read writes it then. None for a call that did not fail: an S3
``304`` raises ``ClientError`` and leaves the span Unset. Every other ``3xx`` error is a failure,
also in the contrib releases that leave its span Unset.

Messaging keys (semantic conventions v1.45, specs/semconv-v1.45 SV-D4, task
SM4): ``messaging.system.name`` (``aws.sqs``, ``aws.sns``) on every SQS and SNS
span, and next to it ``messaging.system`` with the v1.43 value (``aws_sqs``,
``aws.sns``), which released 0.2.x output carried, unless
``OTEL_SEMCONV_STABILITY_OPT_IN`` holds ``messaging`` without ``messaging/dup``.
contrib's keys from before v1.43 are replaced in every mode: ``messaging.url``
and ``aws.queue_url`` by ``aws.sqs.queue.url``, ``messaging.destination`` by
``messaging.destination.name``, ``http.status_code`` by
``http.response.status_code``; ``messaging.destination_kind`` has no v1.45 key.

Attribute values (A30, contract D1 "AWS service attribute values"):
on DynamoDB spans ``db.system.name=aws.dynamodb``
next to contrib's legacy ``db.system=dynamodb`` (the legacy key dropped in the
stable database mode); ``server.port`` 80 for a portless ``http://`` endpoint.
Span names, kinds and RPC keys (ruled 2026-11-06, kinds amended 2026-11-08):
every AWS call span is ``<Service>.<Operation>``, CLIENT except SQS/SNS send
(PRODUCER) and receive (CONSUMER); the RPC keys follow
``OTEL_SEMCONV_STABILITY_OPT_IN`` (:func:`aws_call_span`).
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Any
from urllib.parse import urlparse

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from staffops_otel_helper import _scope
from staffops_otel_helper._call_failure import contained, write_call_record
from staffops_otel_helper._db_status import _ErrorDescriptionDroppingTracer, _ErrorDescriptionDroppingTracerProvider
from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._failure import error_type
from staffops_otel_helper._record_text import safe_aws_text
from staffops_otel_helper._semconv import MODE_BOTH, MODE_CURRENT, legacy_db_keys_enabled, opt_in_mode
from staffops_otel_helper._spans import is_recording, own_span
from staffops_otel_helper.config import ascii_lower

#: AWS error codes are a bounded set of PascalCase identifiers (Go and Node use the same pattern).
AWS_ERROR_CODE = re.compile(r"^[A-Z][A-Za-z0-9]{1,63}$")

_log = logging.getLogger("staffops_otel_helper._aws_status")

#: Attributes never recorded on AWS spans.
DROPPED_ATTRIBUTES = frozenset({"aws.dynamodb.item_collection_metrics"})

#: A messaging system as any contrib version writes it → its registry values:
#: ``messaging.system.name`` (v1.45) and ``messaging.system`` (v1.43). contrib
#: 0.63b0–0.67b1 writes ``messaging.system`` ``aws.sqs`` and ``aws.sns``
#: (``extensions/sqs.py``, ``sns.py``). The same table in Go ``ext/otelaws``.
MESSAGING_SYSTEMS = {
    "aws.sqs": ("aws.sqs", "aws_sqs"),
    "aws_sqs": ("aws.sqs", "aws_sqs"),
    "aws.sns": ("aws.sns", "aws.sns"),
    "aws_sns": ("aws.sns", "aws.sns"),
}
_MESSAGING_SYSTEM_KEYS = ("messaging.system.name", "messaging.system")

#: contrib keys from before semconv v1.43 → the v1.45 key (None: there is none).
REPLACED_KEYS = {
    "messaging.url": "aws.sqs.queue.url",
    "aws.queue_url": "aws.sqs.queue.url",
    "http.status_code": "http.response.status_code",
    "messaging.destination": "messaging.destination.name",
    "messaging.destination_kind": None,
}

#: Legacy ``db.system`` (contrib ``extensions/dynamodb.py``) → semconv v1.45
#: ``db.system.name`` (``registry/attributes/db.md``: ``aws.dynamodb``). A30.
DB_SYSTEM_NAMES = {"dynamodb": "aws.dynamodb"}


def map_aws_attributes(attributes: Any, legacy_messaging: bool = True, present: Any = ()) -> dict:
    """The attributes recorded of a contrib botocore batch (A27 drops, A30 and SM4 mapping).

    Drops :data:`DROPPED_ATTRIBUTES` and ``error.type`` (owned by the status
    rule); writes the messaging system, read from either key, as
    ``messaging.system.name`` and, with ``legacy_messaging``, as
    ``messaging.system`` (:data:`MESSAGING_SYSTEMS`; a value not in it passes
    unchanged); replaces :data:`REPLACED_KEYS`, never over a current key in the batch
    or in ``present`` (the keys already on the span); and adds
    ``db.system.name`` next to a legacy ``db.system`` (:data:`DB_SYSTEM_NAMES`),
    dropping the legacy key when ``OTEL_SEMCONV_STABILITY_OPT_IN`` holds
    ``database`` without ``database/dup`` (contract D1 "Database semconv
    opt-in"; the same rule in Go ``ext/otelaws`` and Node ``-aws``).
    """
    out: dict = {}
    batch = dict(attributes)
    system = next((batch[k] for k in _MESSAGING_SYSTEM_KEYS if isinstance(batch.get(k), str)), None)
    for key, value in batch.items():
        if key in DROPPED_ATTRIBUTES or key == "error.type":
            continue
        if key in _MESSAGING_SYSTEM_KEYS and system is not None:
            name, old = MESSAGING_SYSTEMS.get(system, (system, system))
            out["messaging.system.name"] = name
            if legacy_messaging:
                out["messaging.system"] = old
            continue
        if key in REPLACED_KEYS:
            current = REPLACED_KEYS[key]
            if current is not None and current not in batch and current not in present:
                out[current] = value
            continue
        if key == "db.system" and isinstance(value, str) and value in DB_SYSTEM_NAMES:
            out.setdefault("db.system.name", DB_SYSTEM_NAMES[value])
            if not legacy_db_keys_enabled():
                continue
        out[key] = value
    return out


#: Body-less errors (S3 HEAD): status code → the modeled name, Go's ``http.StatusText``
#: with the spaces removed (Go 1.26), the same fixed table in Node.js (A27 fix round).
STATUS_CODES = {
    400: "BadRequest", 401: "Unauthorized", 402: "PaymentRequired", 403: "Forbidden", 404: "NotFound",
    405: "MethodNotAllowed", 406: "NotAcceptable", 407: "ProxyAuthenticationRequired", 408: "RequestTimeout",
    409: "Conflict", 410: "Gone", 411: "LengthRequired", 412: "PreconditionFailed",
    413: "RequestEntityTooLarge", 414: "RequestURITooLong", 415: "UnsupportedMediaType",
    416: "RequestedRangeNotSatisfiable", 417: "ExpectationFailed", 421: "MisdirectedRequest",
    422: "UnprocessableEntity", 423: "Locked", 424: "FailedDependency", 425: "TooEarly",
    426: "UpgradeRequired", 428: "PreconditionRequired", 429: "TooManyRequests",
    431: "RequestHeaderFieldsTooLarge", 451: "UnavailableForLegalReasons", 500: "InternalServerError",
    501: "NotImplemented", 502: "BadGateway", 503: "ServiceUnavailable", 504: "GatewayTimeout",
    505: "HTTPVersionNotSupported", 506: "VariantAlsoNegotiates", 507: "InsufficientStorage",
    508: "LoopDetected", 510: "NotExtended", 511: "NetworkAuthenticationRequired",
}


def aws_error_type(exception: BaseException | None) -> str:
    """The ``error.type`` of a failed AWS call; see the module docstring."""
    if exception is None:
        return "_OTHER"
    response = getattr(exception, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    if not isinstance(error, dict):
        # No AWS error code (a transport error): its class name when that matches.
        name = type(exception).__name__
        return name if AWS_ERROR_CODE.match(name) else "_OTHER"
    code = error.get("Code")
    # The modeled exception class botocore raises (client.exceptions.QueueDoesNotExist,
    # also on the Query protocol of older botocore, where there is no QueryErrorCode).
    modeled = type(exception).__name__ if type(exception).__name__ != "ClientError" else None
    candidates = [code, error.get("QueryErrorCode"), modeled]
    if isinstance(code, str) and code.isascii() and code.isdigit():
        # A body-less error (S3 HeadObject 404): the modeled name is the reason phrase.
        candidates.append(STATUS_CODES.get(int(code)))
    for candidate in candidates:
        if isinstance(candidate, str) and AWS_ERROR_CODE.match(candidate):
            return candidate
    return "_OTHER"


#: Start attributes of a call that its record also has (after :func:`map_aws_attributes`).
RECORD_KEYS = ("rpc.system", "rpc.system.name", "rpc.service", "rpc.method", "db.system.name")
_REQUEST_ID = re.compile(r"[!-~]{1,128}")


def aws_record_attributes(start: Any, exception: BaseException | None) -> dict:
    """What tells the record apart, from the start attributes and the exception.

    ``error.type``, the RPC keys, ``db.system.name`` (DynamoDB), and of the
    response ``http.response.status_code`` and ``aws.request_id``. Never read
    from the span: an unsampled one has no attributes.
    """
    out = {key: start[key] for key in RECORD_KEYS if key in (start or {})}
    out["error.type"] = aws_error_type(exception)
    metadata = _response_metadata(exception)
    status = metadata.get("HTTPStatusCode")
    if isinstance(status, int) and 100 <= status <= 599:
        out["http.response.status_code"] = status
    request_id = metadata.get("RequestId")
    if isinstance(request_id, str) and _REQUEST_ID.fullmatch(request_id):
        out["aws.request_id"] = request_id
    return out


def _response_metadata(exception: BaseException | None) -> dict:
    response = getattr(exception, "response", None)
    metadata = response.get("ResponseMetadata") if isinstance(response, dict) else None
    return metadata if isinstance(metadata, dict) else {}


def _write_aws_record(span: Span, exception: BaseException, start: Any) -> None:
    write_call_record("AWS", span, exception, lambda: aws_record_attributes(start, exception), safe_aws_text)


#: Set on the helper's span of a call: what :class:`_AwsTracer` tells it.
_STREAM = "_staffops_stream"


def _watch_stream(span: Span, start: Any) -> Span:
    """Write the record of a response stream that fails after the call returned (contrib's Bedrock extension).

    It then sets ERROR and ends the span, outside ``start_as_current_span``.
    Returns the span to use: for an unsampled call one of its own (:mod:`_spans`).
    """
    owned = own_span(span)
    if owned is None:
        return span
    set_status, end = owned.set_status, owned.end
    streaming = [False]

    def watched_status(status: Status | StatusCode, description: str | None = None) -> None:
        set_status(status, description)
        code = status.status_code if isinstance(status, Status) else status
        exception = sys.exc_info()[1]
        if streaming[0] and code is StatusCode.ERROR and exception is not None:
            streaming[0] = False
            _write_aws_record(owned, exception, start)

    def watched_end(*args: Any, **kwargs: Any) -> None:
        streaming[0] = False
        end(*args, **kwargs)

    try:
        owned.set_status = watched_status  # type: ignore[method-assign]
        owned.end = watched_end  # type: ignore[method-assign]
        setattr(owned, _STREAM, streaming)
    except AttributeError:  # a span type with __slots__: left as it is
        pass
    return owned


def _sanitize_aws_span(span: Span, legacy_messaging: bool = True) -> Span:
    """Patch ``span``: ERROR without description, ``error.type``, a type-only event, dropped attributes."""
    if not is_recording(span):
        return span  # nothing to write, and the object may be shared (_spans)
    original_status = span.set_status
    original_event = getattr(span, "add_event", None)
    original_attribute = span.set_attribute
    original_attributes = getattr(span, "set_attributes", None)
    errored = [False]  # the call failed (contrib set ERROR): record_exception names error.type

    def present() -> Any:
        return getattr(span, "attributes", None) or ()

    def write_error_type(value: str) -> None:
        # The SDK's set_attribute delegates to set_attributes, which the wrapper
        # below filters: write through the original set_attributes when there is one.
        if original_attributes is not None:
            original_attributes({"error.type": value})
        else:
            original_attribute("error.type", value)

    def set_status(status: Status | StatusCode, description: str | None = None) -> None:
        code = status.status_code if isinstance(status, Status) else status
        if code is not StatusCode.ERROR:
            original_status(status, description)
            return
        # contrib calls set_status inside its except block: the exception being
        # handled names error.type; record_exception refines it when it comes later.
        errored[0] = True
        write_error_type(aws_error_type(sys.exc_info()[1]))
        original_status(Status(StatusCode.ERROR))

    def record_exception(exception: BaseException, attributes: Any = None, timestamp: int | None = None,
                         escaped: bool = False) -> None:
        if errored[0]:
            write_error_type(aws_error_type(exception))
        try:
            original_event("exception", {"exception.type": error_type(exception)}, timestamp=timestamp)
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            contained("AWS", "its span has no exception event", e)

    # error.type is written only by this wrapper, through aws_error_type()
    # (contrib's Bedrock extension writes the exception class name).
    def set_attribute(key: str, value: Any) -> None:
        mapped = map_aws_attributes({key: value}, legacy_messaging, present())
        if original_attributes is not None:
            if mapped:
                original_attributes(mapped)
        else:
            for k, v in mapped.items():
                original_attribute(k, v)

    def set_attributes(attributes: Any) -> None:
        original_attributes(map_aws_attributes(attributes, legacy_messaging, present()))

    try:
        span.set_status = set_status  # type: ignore[method-assign]
        span.set_attribute = set_attribute  # type: ignore[method-assign]
        if original_event is not None:
            span.record_exception = record_exception  # type: ignore[method-assign]
        if original_attributes is not None:
            span.set_attributes = set_attributes  # type: ignore[method-assign]
    except AttributeError:  # a span type with __slots__: left as it is
        pass
    return span


#: RPC convention generations (contract D1 "AWS RPC keys", ruled 2026-11-06, A30).
RPC_LEGACY, RPC_STABLE, RPC_DUP = "legacy", "rpc", "rpc/dup"

#: Span kind of the SQS/SNS send and receive calls (contract D1 "AWS service attribute values",
#: owner amendment 2026-11-08); every other AWS call is CLIENT.
_MESSAGING_KINDS = {
    ("SQS", "SendMessage"): trace.SpanKind.PRODUCER,
    ("SQS", "SendMessageBatch"): trace.SpanKind.PRODUCER,
    ("SQS", "ReceiveMessage"): trace.SpanKind.CONSUMER,
    ("SNS", "Publish"): trace.SpanKind.PRODUCER,
    ("SNS", "PublishBatch"): trace.SpanKind.PRODUCER,
}


def rpc_mode(value: str | None = None) -> str:
    """The RPC generation ``OTEL_SEMCONV_STABILITY_OPT_IN`` selects for AWS spans (A30).

    ``rpc/dup`` wins over ``rpc`` (semconv ``rpc-spans.md``); the tokens are
    read by :func:`~staffops_otel_helper._semconv.opt_in_mode`. Default: the
    legacy keys contrib writes.
    """
    return {MODE_BOTH: RPC_DUP, MODE_CURRENT: RPC_STABLE}.get(opt_in_mode("rpc", value), RPC_LEGACY)


def legacy_messaging_enabled(value: str | None = None) -> bool:
    """Whether ``messaging.system`` is written next to ``messaging.system.name`` (SV-D4).

    Yes unless the value (default: the environment) holds ``messaging`` without ``messaging/dup``.
    """
    return opt_in_mode("messaging", value) != MODE_CURRENT


def aws_call_span(name: Any, kind: Any, attributes: Any, mode: str) -> tuple[Any, Any, Any]:
    """Name, kind and attributes of a contrib botocore span at start (A30, contract D1).

    An AWS SDK call span (``rpc.system=aws-api`` with ``rpc.service`` and
    ``rpc.method``) is named ``<Service>.<Operation>`` (semconv ``aws-sdk.md``
    ``span.aws.client``; owner ruling Q3 (b)): contrib names an SNS publish
    ``<topic> send`` (``extensions/sns.py``). Its kind is PRODUCER on SQS/SNS
    send and publish, CONSUMER on SQS receive, CLIENT otherwise (owner
    amendment 2026-11-08). Bedrock spans (``gen_ai.*`` attributes) keep their
    GenAI name and kind. SNS and SQS spans get ``messaging.operation.name`` =
    the AWS operation (Go maps otelaws's ``publish_input`` to the same value). Then
    the RPC keys follow ``mode``: ``legacy`` as contrib writes them; ``rpc``
    ``rpc.system.name=aws-api`` and ``rpc.method=<Service>/<Operation>``
    without ``rpc.system`` / ``rpc.service``; ``rpc/dup`` both, ``rpc.method``
    holding the current value (one key cannot hold both; ``rpc.service`` keeps
    the service), as Go and Node.js.
    """
    attrs = dict(attributes or {})
    service, method = attrs.get("rpc.service"), attrs.get("rpc.method")
    if attrs.get("rpc.system") != "aws-api" or not isinstance(service, str) or not isinstance(method, str):
        return name, kind, attributes
    if not any(k.startswith("gen_ai.") for k in attrs):
        name, kind = f"{service}.{method}", _MESSAGING_KINDS.get((service, method), trace.SpanKind.CLIENT)
    if any(isinstance(attrs.get(k), str) and attrs[k] in MESSAGING_SYSTEMS for k in _MESSAGING_SYSTEM_KEYS):
        attrs.setdefault("messaging.operation.name", method)
    if mode in (RPC_STABLE, RPC_DUP):
        attrs["rpc.system.name"] = "aws-api"
        attrs["rpc.method"] = f"{service}/{method}"
        if mode == RPC_STABLE:
            attrs.pop("rpc.system", None)
            attrs.pop("rpc.service", None)
    return name, kind, attrs


class _AwsTracer(_ErrorDescriptionDroppingTracer):
    """Tracer for contrib botocore: its spans follow :func:`aws_call_span` and :func:`_sanitize_aws_span`."""

    def __init__(self, tracer: trace.Tracer, mode: str = RPC_LEGACY, legacy_messaging: bool = True) -> None:
        super().__init__(tracer)
        self._mode = mode
        self._legacy_messaging = legacy_messaging

    def start_span(self, *args: Any, **kwargs: Any) -> Span:
        attributes = kwargs.get("attributes")
        if attributes:
            try:
                name = kwargs.get("name", args[0] if args else None)
                name, kind, attributes = aws_call_span(name, kwargs.get("kind"), attributes, self._mode)
                if args:
                    args = (name, *args[1:])
                else:
                    kwargs["name"] = name
                if kind is not None:
                    kwargs["kind"] = kind
            except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
                warn_contained(_log, "aws:span-start", e,
                               "[OtelHelper] an AWS call span keeps the instrumentation's name, kind and "
                               "attributes (%s).", type(e).__name__)
            # error.type at start is kept as before (contrib sets none there).
            start_error = {k: v for k, v in dict(attributes).items() if k == "error.type"}
            kwargs["attributes"] = {**map_aws_attributes(attributes, self._legacy_messaging), **start_error}
        span = _sanitize_aws_span(self._tracer.start_span(*args, **kwargs), self._legacy_messaging)
        return _watch_stream(span, kwargs.get("attributes"))

    @property
    def _reports_failures(self) -> bool:
        return True

    def _call_returned(self, span: Span) -> None:
        streaming = getattr(span, _STREAM, None)
        if streaming is not None:
            streaming[0] = True  # until the span ends; contrib ends every other call's now

    def _call_failed(self, span: Span, exception: BaseException, attributes: Any) -> None:
        """``exception`` leaves an AWS call: what contrib and ``use_span`` do, without text, and the record (A53).

        Only ``304 Not Modified`` is no failure. Newer contrib releases set the status themselves
        (``set_status_on_exception=False``) and leave it Unset for every ``3xx``: it is set here.
        """
        if not isinstance(exception, Exception):
            return
        failed = _response_metadata(exception).get("HTTPStatusCode") != 304
        try:
            if is_recording(span):
                span.record_exception(exception)
                if failed:
                    span.set_status(Status(StatusCode.ERROR))
        except Exception as e:  # noqa: BLE001 - the application gets its own exception
            contained("AWS", "its span has no ERROR status", e)
        if failed:
            try:
                _, _, start = aws_call_span(None, None, attributes, self._mode)
                start = map_aws_attributes(start or {}, self._legacy_messaging)
            except Exception as e:  # noqa: BLE001
                contained("AWS", "its log record has no attributes", e)
                start = {}
            _write_aws_record(span, exception, start)


class _AwsTracerProvider(_ErrorDescriptionDroppingTracerProvider):
    def __init__(self, provider: trace.TracerProvider, mode: str = RPC_LEGACY, legacy_messaging: bool = True) -> None:
        super().__init__(provider)
        self._mode = mode
        self._legacy_messaging = legacy_messaging

    def get_tracer(self, *args: Any, **kwargs: Any) -> trace.Tracer:
        # Every per-service tracer of contrib under StaffOps.OtelHelper.AWS, its schema URL kept (SV-D11).
        return _AwsTracer(_scope.get_tracer(self._provider, _scope.AWS, *args, **kwargs), self._mode,
                          self._legacy_messaging)


def server_attributes(endpoint_url: str) -> dict:
    """``server.address`` / ``server.port`` of a botocore endpoint URL (A30, ruling Q6).

    contrib's ``utils.get_server_attributes`` writes ``parsed.port or 443``, so
    a portless ``http://`` endpoint (LocalStack, a proxy) got 443; the port
    follows the scheme here, as in Go and URL semantics: the URL's port, else
    443 for ``https``, 80 for ``http`` (any other scheme: 443, contrib's value).
    An out-of-range port (``ValueError`` from ``urlparse``) records no
    ``server.port``, as Go (D1, review L4, 2026-11-08).
    """
    parsed = urlparse(endpoint_url)
    attributes: dict = {}
    if parsed.hostname:
        attributes["server.address"] = parsed.hostname
        try:
            port = parsed.port
        except ValueError:  # an out-of-range port: no server.port, as Go
            return attributes
        attributes["server.port"] = port or (80 if ascii_lower(parsed.scheme or "") == "http" else 443)
    return attributes


_PATCHED = "_staffops_server_attributes"


def _patch_server_attributes() -> None:
    """Point contrib's module-level ``get_server_attributes`` at :func:`server_attributes` (once).

    contrib botocore 0.63b0–0.67b1 calls it by its module global name
    (``__init__.py:263/423`` in 0.63b0, ``:264/423`` in 0.67b1); a release
    without it leaves contrib's own rule, warned once (``tests/test_a30.py``
    asserts the port, so such a release fails the suite).
    """
    try:
        import opentelemetry.instrumentation.botocore as contrib
    except ImportError:
        return
    if not callable(getattr(contrib, "get_server_attributes", None)):
        # Failures are loud (AGENTS principle 8; review L5, 2026-11-08).
        warn_once_per_process(_log, "aws-server-attributes", "[OtelHelper] contrib botocore has no get_server_attributes; "
                              "a portless http:// AWS endpoint keeps contrib's server.port.")
        return
    if not getattr(contrib, _PATCHED, False):
        contrib.get_server_attributes = server_attributes
        setattr(contrib, _PATCHED, True)


def aws_instrument_kwargs() -> dict:
    """``instrument()`` kwargs every helper path uses for contrib botocore (A27, A30).

    Shared by ``instrument_aws()`` and the deprecated ``AWS`` flag of
    ``setup_telemetry()`` (``instrumentation.configure_instrumentations``).
    The RPC and messaging modes are read here, once per instrumentation (as Go's ``Instrument``).
    """
    _patch_server_attributes()
    return {"tracer_provider": _AwsTracerProvider(trace.get_tracer_provider(), rpc_mode(), legacy_messaging_enabled()),
            # contrib's Bedrock gen_ai metrics under the same scope (SV-D11).
            "meter_provider": _scope.RescopedMeterProvider(_scope.AWS)}
