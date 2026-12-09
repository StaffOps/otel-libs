"""URL query redaction on every span the helper's TracerProvider starts (contract task A28, 2026-11-03)."""

import logging
import re
import traceback
from typing import Any
from urllib.parse import unquote

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor
from opentelemetry.trace import Span, SpanKind, Status

from staffops_otel_helper._diag import warn_contained
from staffops_otel_helper._text_bound import MAX_SCAN, cut_middle, cut_text, scan_window


#: Query parameters whose values are written as ``REDACTED`` (contract design D1
#: "URL query redaction", A28): request signatures and the credentials and
#: session tokens that travel with them — AWS SigV4 (``X-Amz-Signature``,
#: ``X-Amz-Credential``, ``X-Amz-Security-Token``) and SigV2
#: (``AWSAccessKeyId``, ``Signature``), Google Cloud Storage
#: (``X-Goog-Signature``), Azure SAS (``sig``): a superset of the semconv /
#: contrib util-http default (``AWSAccessKeyId``, ``Signature``, ``sig``,
#: ``X-Goog-Signature``). The same list in Go and Node.js; names match exactly
#: (case-sensitive), after percent-decoding. Since A30 (2026-11-05) also the
#: OAuth 2.0 bearer token in a query (``access_token``, RFC 6750 section 2.3)
#: and the Google Cloud Storage signed-URL credential (``X-Goog-Credential``,
#: V4; ``GoogleAccessId``, V2).
REDACTED_QUERY_PARAMS = ("sig", "Signature", "AWSAccessKeyId", "X-Goog-Signature",
                         "X-Amz-Signature", "X-Amz-Credential", "X-Amz-Security-Token",
                         "access_token", "X-Goog-Credential", "GoogleAccessId")
_REDACTED_SET = frozenset(REDACTED_QUERY_PARAMS)
#: Bytes (UTF-8) of a recorded query, and of a fragment (contract design D1, amendment of 2026-12-09, task A69;
#: the same in every language). Redaction makes a short value longer, and a client chooses the query.
MAX_QUERY = 2048
_REDACTED = "REDACTED"
#: ``url.full`` keeps a ``#fragment``; ASGI writes ``http.url``/``http.target``
#: with the whole query unquoted, so everything after the first ``?`` is query.
_URL_KEYS = ("url.full",)
_WHOLE_QUERY_KEYS = ("http.url", "http.target")
_QUERY_KEYS = frozenset({"url.full", "http.url", "http.target", "url.query"})
_ATTRIBUTE_KEYS = _QUERY_KEYS | {"url.path"}
#: Bytes (UTF-8) of a recorded path (contract design D1, amendment of 2026-12-09, task A71; the
#: same in every language and the same number as :data:`MAX_QUERY`). A client chooses the path.
MAX_PATH = 2048
_CLOSING_PATH = "/" + "REDACTED"
#: A listed parameter inside free text (a status description, an exception
#: message or stacktrace): ``?name=value`` / ``&name=value``. A name without
#: ``=`` is matched too and kept: else the search starts again at every ``?``
#: inside it, which takes quadratic time.
_TEXT_PARAM = re.compile(r"(?<=[?&])([^=&\s'\"#)]+)(=[^&\s'\"#)]*)?")
_log = logging.getLogger("staffops_otel_helper._url_redaction")


def _size(text: str) -> int:
    """Bytes of ``text`` in UTF-8."""
    return len(text) if text.isascii() else len(text.encode("utf-8", "surrogatepass"))


def redact_query(query: str) -> str:
    """``query`` (no ``?``) with the listed values replaced, at most :data:`MAX_QUERY` bytes long.

    Names are percent-decoded before the exact (case-sensitive) match; ``;``
    is not a separator, and a lower-case name is not a listed one (both kept
    by design, D1 "URL query redaction"). Every other byte is kept as written.
    One last ``REDACTED`` stands for the parameters that do not fit, which are
    not read: the cut is never inside a parameter, and a second pass changes nothing.
    """
    out: list[str] = []
    size, start = -1, 0  # bytes of "&".join(out), and where the next part starts
    kept = 0  # how many parts leave room for the closing one
    while True:
        end = query.find("&", start)
        last = end < 0
        part = query[start:] if last else query[start:end]
        key, eq, _ = part.partition("=")
        # A name without "=" has no value: kept. One that cannot fit is not decoded.
        if eq and len(key) < MAX_QUERY and unquote(key) in _REDACTED_SET:
            part = f"{key}={_REDACTED}"
        size += 1 + _size(part)
        if size > MAX_QUERY:
            out[kept:] = [_REDACTED]
            break
        out.append(part)
        if size + 1 + len(_REDACTED) <= MAX_QUERY:
            kept = len(out)
        if last:
            break
        start = end + 1
    return "&".join(out)


def _bound_fragment(text: str) -> str:
    """``text`` with a ``#`` fragment above :data:`MAX_QUERY` bytes written as ``#REDACTED``.

    A raw ``#`` in a received query turns the rest into a fragment when a proxy
    builds a URL from it.
    """
    before, sep, fragment = text.partition("#")
    return f"{before}#{_REDACTED}" if sep and _size(fragment) > MAX_QUERY else text


def bound_path(path: str) -> str:
    """``path`` with at most :data:`MAX_PATH` bytes: whole segments and a closing ``/REDACTED`` (task A71).

    A path that fits is kept as it is. A longer one keeps its longest prefix
    that ends just before a ``/`` and leaves room for ``/REDACTED``; with no
    such ``/`` it is ``/REDACTED`` (``REDACTED`` when it did not start with
    ``/``). The cut is never inside a segment, an escape or a character, and a
    second pass changes nothing. Reads at most :data:`MAX_PATH` characters.
    """
    if len(path) <= MAX_PATH // 4 or _size(path) <= MAX_PATH:
        return path
    room = MAX_PATH - len(_CLOSING_PATH)
    # kept: how many characters fit in room bytes; a "/" at an index up to kept can end the prefix.
    size = kept = 0
    for char in path[:room]:
        size += 1 if char < "\x80" else _size(char)
        if size > room:
            break
        kept += 1
    at = path.rfind("/", 0, kept + 1)
    return path[:at] + _CLOSING_PATH if at >= 0 else _REDACTED


#: A scheme, only at the start of a value (review M1: a ``://`` inside a path is no scheme).
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


def _bound_url_path(url: str, path_only: bool = False) -> str:
    """``url`` (no query, no fragment) with its path bounded (:func:`bound_path`); scheme and authority kept.

    A value that does not start with ``scheme://``, and every value with
    ``path_only`` (``http.target``), is a path as a whole.
    """
    if len(url) <= MAX_PATH // 4 or _size(url) <= MAX_PATH:
        return url
    scheme = None if path_only else _SCHEME.match(url)
    if scheme is None:
        return bound_path(url)
    slash = url.find("/", scheme.end())
    if slash < 0:
        return url  # no path: the authority is not cut
    return url[:slash] + bound_path(url[slash:])


def _bound_before_query(text: str) -> str:
    """What comes before a URL's first ``?``: its path bounded, a ``#`` fragment in it bounded."""
    base, sep, fragment = text.partition("#")
    return f"{_bound_url_path(base)}{_bound_fragment(sep + fragment)}" if sep else _bound_url_path(text)


def _redact_url(url: str, keep_fragment: bool = True, path_only: bool = False) -> str:
    before, sep, rest = url.partition("?")
    if not keep_fragment:
        before = _bound_url_path(before, path_only)
        return f"{before}?{redact_query(rest)}" if sep else before
    if not sep:
        return _bound_before_query(url)
    query, hash_sep, fragment = rest.partition("#")
    return f"{_bound_before_query(before)}?{redact_query(query)}{_bound_fragment(hash_sep + fragment)}"


def redact_attribute(key: str, value: Any) -> Any:
    """The value recorded for ``key`` (one of the URL attributes), else ``value`` unchanged."""
    if not isinstance(value, str):
        return value
    if key == "url.query":
        return redact_query(value)
    if key == "url.path":
        return bound_path(value)
    if key in _URL_KEYS:
        return _redact_url(value)
    if key in _WHOLE_QUERY_KEYS:
        return _redact_url(value, keep_fragment=False, path_only=key == "http.target")
    return value


def redact_text(text: str) -> str:
    """``text`` with every ``?name=value`` / ``&name=value`` of a listed name redacted."""
    if not isinstance(text, str) or ("?" not in text and "&" not in text):
        return text

    def replace(match: re.Match) -> str:
        name = match.group(1)
        if match.group(2) is None:
            return name
        # "&amp;name=" (an HTML-escaped "&"): the name is matched without "amp;".
        bare = name[4:] if name.startswith("amp;") else name
        return f"{name}=REDACTED" if unquote(bare) in _REDACTED_SET else match.group(0)

    return _TEXT_PARAM.sub(replace, text)


def bounded_text(text: Any) -> Any:
    """A failure text (a status description, an exception event's message): redacted, at most 4096 characters.

    :func:`redact_text` reads only the first :data:`MAX_SCAN` characters; the
    cut comes after it (task A71, :mod:`_text_bound`).
    """
    if not isinstance(text, str):
        return text
    return cut_text(redact_text(text[:MAX_SCAN]), cut=len(text) > MAX_SCAN)


def bounded_stack(text: Any) -> Any:
    """A stack of an exception event: its first and last :data:`MAX_SCAN` characters redacted, then cut to 12 KiB."""
    if not isinstance(text, str):
        return text
    return cut_middle(redact_text(scan_window(text)))


def _redact_attributes(attributes: Any) -> Any:
    if not attributes:
        return attributes
    out = dict(attributes)
    for key, value in out.items():
        if key in _ATTRIBUTE_KEYS:
            out[key] = redact_attribute(key, value)
        elif key == "exception.message":
            out[key] = bounded_text(value)
        elif key == "exception.stacktrace":
            out[key] = bounded_stack(value)
        elif isinstance(value, str):
            out[key] = redact_text(value)
    return out


def _not_redacted(site: str, error: BaseException) -> None:
    """Warn once per process, ``site`` and exception type that a redaction step failed (A70). Never raises.

    The value is then written fail-closed (:func:`_closed_attribute`,
    :func:`_closed_text`; coordinator decision 2026-12-09). Only the exception
    type is printed.
    """
    warn_contained(_log, f"url-redaction:{site}", error,
                   "[OtelHelper] URL redaction failed on a span (%s, %s): the query and any free text it "
                   "protects are written as REDACTED.", site, type(error).__name__)


def _closed_attribute(key: str, value: Any) -> Any:
    """What a URL attribute records when its redaction failed: nothing of its query (fail closed). Never raises.

    ``url.query`` is ``REDACTED``; ``url.full`` and ``http.url`` keep scheme,
    host, port and path (no userinfo, no fragment), then ``?REDACTED`` when
    they had a query; ``http.target`` keeps its path, then ``?REDACTED``;
    ``url.path`` is kept. A path above :data:`MAX_PATH` bytes is ``/REDACTED``
    (task A71 review L1). Anything this cannot take apart is ``REDACTED`` as a
    whole. Uses none of the redaction functions, which are what failed.
    """
    try:
        if not isinstance(value, str):
            return _REDACTED
        if key == "url.query":
            return _REDACTED
        if key == "url.path":
            return _closed_path(value)
        before, sep, _rest = value.partition("?")
        before = before.partition("#")[0]
        if key == "http.target":
            return f"{_closed_path(before)}?{_REDACTED}" if sep else _closed_path(before)
        scheme, colon_slashes, after = before.partition("://")
        if not colon_slashes or not scheme.isascii() or not scheme.replace("+", "").replace("-", "").replace(
                ".", "").isalnum():
            return _REDACTED
        authority, slash, path = after.partition("/")
        host = authority.rpartition("@")[2]
        path = _closed_path(slash + path)
        return f"{scheme}://{host}{path}" + (f"?{_REDACTED}" if sep else "")
    except Exception:  # noqa: BLE001 - nothing left to take apart: the whole value
        return _REDACTED


def _closed_path(path: str) -> str:
    """A path in a fail-closed value: as it is up to :data:`MAX_PATH` bytes, else ``/REDACTED``."""
    return path if len(path) <= MAX_PATH // 4 or _size(path) <= MAX_PATH else _CLOSING_PATH


def _closed_text(value: Any) -> Any:
    """Free text whose redaction failed: ``REDACTED`` (fail closed); a non-string value is kept."""
    return _REDACTED if isinstance(value, str) else value


def _closed_attributes(attributes: Any, url_only: bool = False) -> Any:
    """``attributes`` after a failed redaction: URL keys fail closed, other strings too unless ``url_only``.

    ``exception.type`` is kept: the SDK's ``record_exception`` passes its event
    through ``add_event``, and a class name holds no query.

    Each item is taken on its own; a mapping that cannot be listed records
    nothing (``None``). Never raises.
    """
    if not attributes:
        return attributes
    try:
        out = {}
        for key, value in dict(attributes).items():
            if isinstance(key, str) and key in _ATTRIBUTE_KEYS:
                out[key] = _closed_attribute(key, value)
            elif url_only or key == "exception.type":  # a class name holds no query
                out[key] = value
            else:
                out[key] = _closed_text(value)
        return out
    except Exception:  # noqa: BLE001 - not even listable: nothing of it is recorded
        return None


def _wrap_span(span: Span) -> None:
    """Patch the live span so every later URL attribute, status description and event is redacted.

    Instrumentations write URL attributes after start too (ASGI 0.67b1 sets
    ``url.query``/``http.target`` again when the response starts), and a
    failed client call puts the URL in its status and exception (urllib3
    ``MaxRetryError``). The wrappers never raise: on an internal failure the
    original call runs with the value written fail-closed (coordinator
    decision 2026-12-09, task A70): the query part ``REDACTED``, free text
    ``REDACTED``, the rest kept.
    """
    original_attribute = span.set_attribute
    original_attributes = getattr(span, "set_attributes", None)
    original_status = span.set_status
    original_record = getattr(span, "record_exception", None)
    original_event = getattr(span, "add_event", None)

    def set_attribute(key: str, value: Any) -> Any:
        protected = isinstance(key, str) and key in _ATTRIBUTE_KEYS
        if protected:
            try:
                value = redact_attribute(key, value)
            except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
                _not_redacted("attribute", e)
                value = _closed_attribute(key, value)
        return original_attribute(key, value)

    def set_attributes(attributes: Any) -> Any:
        try:
            attributes = {k: (redact_attribute(k, v) if k in _ATTRIBUTE_KEYS else v)
                          for k, v in dict(attributes).items()}
        except Exception as e:  # noqa: BLE001
            _not_redacted("attributes", e)
            attributes = _closed_attributes(attributes, url_only=True)
            if attributes is None:
                return None  # cannot be listed: nothing of it is recorded
        return original_attributes(attributes)

    def set_status(status: Any, description: str | None = None) -> Any:
        try:
            if isinstance(status, Status) and status.description:
                status = Status(status.status_code, bounded_text(status.description))
            if description:
                description = bounded_text(description)
        except Exception as e:  # noqa: BLE001
            _not_redacted("status", e)
            if isinstance(status, Status) and status.description:
                status = Status(status.status_code, _REDACTED)
            if description:
                description = _REDACTED
        return original_status(status, description)

    def record_exception(exception: BaseException, attributes: Any = None, timestamp: int | None = None,
                         escaped: bool = False) -> Any:
        try:
            printed = traceback.TracebackException(type(exception), exception, exception.__traceback__)
            # The message line as the message: redacted and cut first, so the stack keeps its type line (A71).
            printed._str = bounded_text(str(printed._str))  # noqa: SLF001 - the formatted message
            stacktrace = "".join(printed.format())
            extra = {"exception.message": bounded_text(str(exception)),
                     "exception.stacktrace": bounded_stack(stacktrace),
                     **(_redact_attributes(attributes) or {})}
        except Exception as e:  # noqa: BLE001
            _not_redacted("exception-event", e)
            extra = {"exception.message": _REDACTED, "exception.stacktrace": _REDACTED,
                     **(_closed_attributes(attributes) or {})}
        return original_record(exception, attributes=extra, timestamp=timestamp, escaped=escaped)

    def add_event(name: str, attributes: Any = None, timestamp: int | None = None) -> Any:
        try:
            attributes = _redact_attributes(attributes)
        except Exception as e:  # noqa: BLE001
            _not_redacted("event", e)
            attributes = _closed_attributes(attributes)
        return original_event(name, attributes, timestamp)

    try:
        span.set_attribute = set_attribute  # type: ignore[method-assign]
        span.set_status = set_status  # type: ignore[method-assign]
        if original_attributes is not None:
            span.set_attributes = set_attributes  # type: ignore[method-assign]
        if original_record is not None:
            span.record_exception = record_exception  # type: ignore[method-assign]
        if original_event is not None:
            span.add_event = add_event  # type: ignore[method-assign]
    except AttributeError:  # a span type with __slots__: left as it is
        pass


class UrlQueryRedactionProcessor(SpanProcessor):
    """Redacts the :data:`REDACTED_QUERY_PARAMS` values on every span the helper's provider starts (A28).

    contrib util-http redacts only ``AWSAccessKeyId``, ``Signature``, ``sig``
    and ``X-Goog-Signature`` in client ``url.full`` (``PARAMS_TO_REDACT``,
    0.63b0–0.67b1), so a presigned SigV4 URL kept its credential, signature
    and session token; the ASGI server writes ``url.query`` unredacted
    (``_set_http_target``), at start and again later. ``on_start`` rewrites
    the start attributes and patches the live span (:func:`_wrap_span`), so
    later attribute writes, the status description and exception events are
    redacted too. One rule for every span of the helper's provider; no
    instrumentation patched. A foreign global TracerProvider gets no redaction.
    """

    def on_start(self, span: Span, parent_context=None) -> None:
        try:
            attributes = getattr(span, "attributes", None) or {}
            has_url = False
            for key in _ATTRIBUTE_KEYS:
                value = attributes.get(key)
                has_url = has_url or value is not None
                redacted = redact_attribute(key, value)
                if redacted != value:
                    span.set_attribute(key, redacted)
            # Only spans that carry or may later carry a URL: HTTP client/server spans.
            if has_url or getattr(span, "kind", None) in (SpanKind.CLIENT, SpanKind.SERVER):
                _wrap_span(span)
        except Exception as e:  # noqa: BLE001 - a processor never raises into the span start
            _not_redacted("span-start", e)
            self._close_start(span)

    @staticmethod
    def _close_start(span: Span) -> None:
        """After a failed ``on_start``: the URL start attributes fail closed, and the span is still patched."""
        has_url = False
        try:
            attributes = getattr(span, "attributes", None) or {}
            for key in _ATTRIBUTE_KEYS:  # url.path too, bounded (review L1)
                value = attributes.get(key)
                if value is not None:
                    has_url = True
                    span.set_attribute(key, _closed_attribute(key, value))
        except Exception as e:  # noqa: BLE001 - not even that: say so, never raise
            _not_redacted("span-start-closed", e)
            # The attributes cannot be read: every URL key is written REDACTED, unread (url.path too: its
            # length cannot be checked, review L1).
            has_url = True
            for key in sorted(_ATTRIBUTE_KEYS):
                try:
                    span.set_attribute(key, _REDACTED)
                except Exception:  # noqa: BLE001 - the span refuses writes too: nothing more to do
                    pass
        try:
            if has_url or getattr(span, "kind", None) in (SpanKind.CLIENT, SpanKind.SERVER):
                _wrap_span(span)
        except Exception as e:  # noqa: BLE001
            _not_redacted("span-wrap", e)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
