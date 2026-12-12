"""The text of a Redis or AWS failure record (contract design D16, amendment of 2026-12-08, tasks A52 and A53).

A Redis reply quotes what the client sent: the arguments of an unknown command,
an ACL modifier with its password, a key, a consumer group. An AWS error text
can hold a signature, a session token, a presigned URL or a response body, and
so can a Redis one when a credentials provider fails inside the call. The record
keeps the text without them. The same rules and test vectors in Go
(``ext/otelredis`` ``recordtext.go``) and Node.js (``otel-helper``
``credentials.ts``, ``-redis`` ``record-text.ts``).
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from staffops_otel_helper._text_bound import CUT_MARKER, MAX_SCAN, MAX_TEXT, cut_end
from staffops_otel_helper._url_redaction import REDACTED_QUERY_PARAMS

# MAX_TEXT (characters kept), MAX_SCAN (characters the rules read: the cut to
# MAX_TEXT is after the masking) and CUT_MARKER are the rule of every helper
# failure text (:mod:`_text_bound`, task A71); the cut is never inside a percent escape.

_ARGS_INTRO = "with args beginning with:"
#: What Redis and its search module write before an argument they do not quote.
_UNQUOTED_INTROS = ("Unknown option given: ", " near ", "Unknown node ", "node address specified: ")
_COMMAND_INTRO = "unknown command "
# Not inside a word: "can't". The b of a bytes literal is no word: b'value'.
_OPENING_QUOTE = re.compile(r"(?:(?<![^\W_])|(?<=\bb))['\"`]")
_COMMAND_NAME = re.compile(r"[A-Za-z0-9_.|-]{1,64}")


def _without_arguments(text: str, cut: bool) -> str:
    marker = CUT_MARKER if cut or len(text) > MAX_TEXT else ""
    text = text[:cut_end(text, MAX_TEXT)]
    for intro, mark in ((_ARGS_INTRO, " ?"), *((intro, "?") for intro in _UNQUOTED_INTROS)):
        at = text.find(intro)
        if at >= 0:
            text, marker = f"{text[:at]}{intro}{mark}", ""
    out = []
    while True:
        opening = _OPENING_QUOTE.search(text)
        if opening is None:
            break
        before, quote, rest = text[:opening.start()], opening.group(), text[opening.end():]
        end = rest.rfind(quote)
        value, text = (rest[:end], rest[end + 1:]) if end >= 0 else ("", "")
        if not (_COMMAND_NAME.fullmatch(value) and (before.endswith(_COMMAND_INTRO) or text.startswith(" command"))):
            value = "?"
        out.append(f"{before}{quote}{value}{quote}")
    return "".join(out) + text + marker


def safe_redis_text(text: str) -> str:
    """``text`` without credentials and without the arguments the server writes in it.

    - everything after ``with args beginning with:`` and the
      :data:`_UNQUOTED_INTROS` becomes one ``?``;
    - from an opening quote (``'``, ``"`` or `````, also of a bytes literal) to the
      last quote of that kind, or to the end without one, becomes ``'?'``: a value
      may hold the quote itself;
    - the only quoted part that stays is a command name: ``'get' command``,
      ``unknown command 'FOO'``.
    """
    return _without_arguments(_mask_credentials(text[:MAX_SCAN], len(text) > MAX_SCAN), len(text) > MAX_SCAN)


_NAMES = "|".join(sorted({*(re.escape(n) for n in REDACTED_QUERY_PARAMS if n != "sig"), "Credential",
                          "(?:aws[_ -]?)?secret[_ -]?access[_ -]?key", "(?:aws[_ -]?)?session[_ -]?token",
                          "security[_ -]?token"}, key=len, reverse=True))
# Around a JSON name and value, escaped any number of times or as HTML: " \" \\\" &quot;
_QUOTE = r"(?:\\*[\"']|&quot;|&#34;)?"
_CREDENTIAL_RULES = (
    # A response body the SDK quotes, to the end.
    (re.compile(r"(Further retries may succeed:|Deserialization error for body:|Unable to parse datetime value:).*", re.S),
     r"\1 (not shown)"),
    # An Authorization header, to the end of its line or quote.
    (re.compile(rf"(authorization{_QUOTE}\s*[:=]\s*{_QUOTE})[^\"'\\\r\n]+", re.I), r"\1REDACTED"),
    # name=value, name: value (a canonical request), JSON and escaped JSON.
    (re.compile(rf"(?<![A-Za-z0-9])({_NAMES})({_QUOTE}\s*[:=]\s*{_QUOTE})[^\s\"'&,;<>()\\]+", re.I), r"\1\2REDACTED"),
    # XML.
    (re.compile(rf"(<(?:[A-Za-z0-9_]+:)?(?:{_NAMES})(?:\s[^<>]*)?>)[^<]+", re.I), r"\1REDACTED"),
    # An access key id.
    (re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{8,}"), "REDACTED"),
    # The user and password of a URL: to the last @ of its authority.
    (re.compile(r"(://)[^/\s\"']*@"), r"\1REDACTED@"),
)
# A URL the scan limit cut inside its authority.
_CUT_AUTHORITY = re.compile(r"(://)[^/\s\"']*\Z")


# A query parameter. The name is bounded: without it a text of "?" takes quadratic time.
_QUERY_PARAM = re.compile(r"(?<=[?&])(amp;)?([^=&?\s'\"#)]{1,128})=[^&\s'\"#)]*")
_NOT_JSON = '" is not valid JSON'


def _mask_query_param(match: re.Match) -> str:
    # The A28 names, percent-encoded ones too.
    return f"{match[1] or ''}{match[2]}=REDACTED" if unquote(match[2]) in REDACTED_QUERY_PARAMS else match[0]


def _mask_credentials(text: str, cut: bool) -> str:
    text = _QUERY_PARAM.sub(_mask_query_param, text)
    first, last = text.find('"'), text.rfind(_NOT_JSON)
    if first < last:  # a body V8 quotes, which may hold quotes
        text = f'{text[:first]}"?{text[last:]}'
    for pattern, replacement in _CREDENTIAL_RULES:
        text = pattern.sub(replacement, text)
    return _CUT_AUTHORITY.sub(r"\1REDACTED", text) if cut else text


def safe_aws_text(text: str) -> str:
    """``text`` without credentials, signatures, session tokens, signed URL parameters and quoted response bodies.

    The rest stays, a request value quoted by the service included (ADR-014: the
    detail is in the log).
    """
    cut = len(text) > MAX_SCAN
    masked = _mask_credentials(text[:MAX_SCAN], cut)
    return masked[:cut_end(masked, MAX_TEXT)] + (CUT_MARKER if cut or len(masked) > MAX_TEXT else "")
