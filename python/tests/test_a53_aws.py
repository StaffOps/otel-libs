"""A53 (ADR-014): a failed AWS call has a type-only event and one correlated ERROR record.

Against an in-process fake endpoint; fake credentials only. The same text
vectors as Node.js (``otel-helper/test/credentials.test.cjs``).
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from call_records import Telemetry

from staffops_otel_helper import _aws_status, _call_failure, _diag
from staffops_otel_helper._record_text import CUT_MARKER, MAX_SCAN, MAX_TEXT, safe_aws_text, safe_redis_text

botocore = pytest.importorskip("botocore")
pytest.importorskip("opentelemetry.instrumentation.botocore")
import botocore.session  # noqa: E402
from botocore import exceptions  # noqa: E402
from botocore.config import Config  # noqa: E402
from opentelemetry.instrumentation.botocore import BotocoreInstrumentor  # noqa: E402

KEY_ID, TOKEN = "AKIAEXAMPLEFAKEKEY01", "fake-session-token-a53"
LITERAL = "98765-a53"


class _Handler(BaseHTTPRequestHandler):
    """Answers with ``server.answer``: (status, AWS error type or None, message), counting the requests."""

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802 - http.server API
        self._answer()

    def do_POST(self):  # noqa: N802
        self._answer()

    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.requests += 1
        if self.server.raw is not None:
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(self.server.raw)))
            self.end_headers()
            self.wfile.write(self.server.raw)
            return
        status, code, message = self.server.answer
        if status is None:
            self.server.release.wait(10)
            return
        xml = self.command == "GET"
        body = b"{}"
        if status == 304:
            body = b""
        elif code is not None:
            body = (f"<Error><Code>{code}</Code><Message>{message}</Message></Error>" if xml
                    else json.dumps({"__type": f"x#{code}", "message": message})).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/xml" if xml else "application/x-amz-json-1.0")
        self.send_header("x-amzn-RequestId", "req-a53")
        self.send_header("x-amz-request-id", "req-a53")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def endpoint():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    server.raw = None
    server.requests, server.answer, server.release = 0, (200, None, None), threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


@pytest.fixture(params=[True, False], ids=["sampled", "unsampled"])
def telemetry(request):
    with Telemetry(request.param) as t:
        BotocoreInstrumentor().instrument(tracer_provider=_aws_status._AwsTracerProvider(t.provider))
        yield t
        BotocoreInstrumentor().uninstrument()


def client(service, url, attempts=1, **config):
    return botocore.session.get_session().create_client(
        service, region_name="us-east-1", endpoint_url=url, aws_access_key_id=KEY_ID,
        aws_secret_access_key="fake-secret-example", aws_session_token=TOKEN,
        config=Config(retries={"total_max_attempts": attempts}, s3={"addressing_style": "path"}, **config))


def get_item(url, **options):
    return client("dynamodb", url, **options).get_item(TableName="Table", Key={"pk": {"S": LITERAL}})


def test_failed_calls_write_one_record(endpoint, telemetry):
    get_item(endpoint.url)
    telemetry.check(fails=False, record=False)

    # The service quotes a request value: the record has it (ADR-014), the span does not.
    telemetry.clear()
    endpoint.answer = (400, "ValidationException", f'Invalid UpdateExpression: Syntax error; token: "{LITERAL}"')
    with pytest.raises(exceptions.ClientError):
        get_item(endpoint.url)
    record = telemetry.check(fails=True, record=True)
    assert record["body"].endswith(f'token: "{LITERAL}"')
    assert {k: v for k, v in record.items() if not k.startswith(("exception.", "context", "body", "level"))} == {
        "error.type": "ValidationException", "rpc.system": "aws-api", "rpc.service": "DynamoDB", "rpc.method": "GetItem",
        "db.system.name": "aws.dynamodb", "http.response.status_code": 400, "aws.request_id": "req-a53"}
    assert "test_a53_aws.py" in record["exception.stacktrace"]
    assert all(LITERAL not in repr(dict(s.attributes)) + repr(s.events) for s in telemetry.exporter.get_finished_spans())

    telemetry.clear()
    endpoint.answer = (404, "NoSuchKey", "The specified key does not exist.")
    with pytest.raises(exceptions.ClientError):
        client("s3", endpoint.url).get_object(Bucket="b", Key="k")
    record = telemetry.check(fails=True, record=True)
    assert (record["error.type"], record["rpc.method"], record["http.response.status_code"]) == ("NoSuchKey", "GetObject", 404)
    assert "db.system.name" not in record

    # The canonical request a service quotes has the session token and the key id.
    telemetry.clear()
    canonical = f"'POST\n/\n\nhost:x\nx-amz-date:20261208T000000Z\nx-amz-security-token:{TOKEN}\n\nhost'"
    endpoint.answer = (403, "InvalidSignatureException", f"The Canonical String should have been\n{canonical}\n{KEY_ID}/20261208")
    with pytest.raises(exceptions.ClientError):
        get_item(endpoint.url)
    record = telemetry.check(fails=True, record=True)
    assert "x-amz-security-token:REDACTED" in record["body"]
    assert TOKEN not in repr(record) and KEY_ID not in repr(record)


def test_retries_write_one_record(endpoint, telemetry):
    endpoint.answer = (500, "InternalServerError", "try again")
    with pytest.raises(exceptions.ClientError):
        get_item(endpoint.url, attempts=3)
    assert endpoint.requests == 3
    telemetry.check(fails=True, record=True)


def test_transport_errors(endpoint, telemetry):
    endpoint.answer = (None, None, None)
    with pytest.raises(exceptions.ReadTimeoutError):
        get_item(endpoint.url, read_timeout=0.2)
    record = telemetry.check(fails=True, record=True)
    assert record["error.type"] == "ReadTimeoutError" and "http.response.status_code" not in record
    telemetry.clear()
    with pytest.raises(exceptions.EndpointConnectionError):
        get_item("http://127.0.0.1:1")
    assert telemetry.check(fails=True, record=True)["error.type"] == "EndpointConnectionError"


def test_not_modified_is_no_failure(endpoint, telemetry):
    endpoint.answer = (304, None, None)
    with pytest.raises(exceptions.ClientError):
        client("s3", endpoint.url).get_object(Bucket="b", Key="k", IfNoneMatch="etag")
    telemetry.check(fails=False, record=False, events=1)


@pytest.mark.parametrize(("status", "code"), [(301, "PermanentRedirect"), (302, None), (307, "TemporaryRedirect")])
def test_another_3xx_is_a_failure(endpoint, telemetry, status, code):
    """Newer contrib releases leave the span of every 3xx Unset."""
    endpoint.answer = (status, code, "wrong endpoint")
    with pytest.raises(exceptions.ClientError):
        client("dynamodb", endpoint.url).list_tables()
    record = telemetry.check(fails=True, record=True)
    assert record["http.response.status_code"] == status


def test_a_quoted_response_body_is_dropped(endpoint, telemetry):
    """A cut STS answer: botocore's parser error quotes it, credentials included."""
    endpoint.raw = (b"<AssumeRoleResponse><AssumeRoleResult><Credentials><AccessKeyId>" + KEY_ID.encode()
                    + b"</AccessKeyId><SecretAccessKey>s3cr3t-a53</SecretAccessKey><SessionToken>" + TOKEN.encode())
    with pytest.raises(Exception, match="s3cr3t-a53"):
        client("sts", endpoint.url).assume_role(RoleArn="arn:aws:iam::123456789012:role/x", RoleSessionName="session")
    record = telemetry.check(fails=True, record=True)
    assert "s3cr3t-a53" not in repr(record) and TOKEN not in repr(record) and "AssumeRoleResult" not in record["body"]
    assert record["body"].endswith("Further retries may succeed: (not shown)")


def test_a_failure_inside_the_handling_of_another(telemetry):
    """The text of the other library's exception is not in the stack."""
    tracer = _aws_status._AwsTracerProvider(telemetry.provider).get_tracer("t")
    with pytest.raises(OSError):
        with tracer.start_as_current_span("x"):
            try:
                raise LookupError("unknown command 'X', with args beginning with: 's3cr3t-a53'")
            except LookupError:
                raise OSError("refused")
    record = telemetry.check(fails=True, record=True)
    texts = [line for line in record["exception.stacktrace"].splitlines() if not line.startswith(" ")]
    assert "LookupError" in texts and not any("s3cr3t-a53" in line for line in texts), texts


def test_interrupted_call_writes_no_record(telemetry):
    tracer = _aws_status._AwsTracerProvider(telemetry.provider).get_tracer("t")
    with pytest.raises(KeyboardInterrupt):
        with tracer.start_as_current_span("x"):
            raise KeyboardInterrupt
    telemetry.check(fails=False, record=False)


def _stream(tracer, error=None, ended=False):
    """What contrib's Bedrock extension does: the span outlives the call and ends with the stream."""
    with tracer.start_as_current_span("x", end_on_exit=False, set_status_on_exception=False,
                                      attributes={"rpc.system": "aws-api", "rpc.service": "B", "rpc.method": "M"}) as span:
        pass
    if ended or error is None:
        span.end()
    if error is not None:
        try:
            raise error
        except Exception as e:  # noqa: BLE001
            span.set_status(_aws_status.Status(_aws_status.StatusCode.ERROR, str(e)))
            if not ended:
                span.end()


def test_a_stream_that_fails_while_it_is_read(telemetry):
    tracer = _aws_status._AwsTracerProvider(telemetry.provider).get_tracer("t")
    error = exceptions.EventStreamError({"Error": {"Code": "ThrottlingException", "Message": f"slow {KEY_ID}"}}, "ConverseStream")
    _stream(tracer, error)
    record = telemetry.check(fails=True, record=True, events=0)
    assert (record["error.type"], record["rpc.method"]) == ("ThrottlingException", "M") and KEY_ID not in repr(record)
    for options in ({}, {"error": error, "ended": True}):  # success; an error after the span ended
        telemetry.clear()
        _stream(tracer, **options)
        telemetry.check(fails=False, record=False)


def test_rpc_keys_follow_the_mode(telemetry):
    start = {"rpc.system": "aws-api", "rpc.service": "SQS", "rpc.method": "SendMessage"}
    for mode, expected in ((_aws_status.RPC_STABLE, {"rpc.system.name": "aws-api", "rpc.method": "SQS/SendMessage"}),
                           (_aws_status.RPC_DUP, {**start, "rpc.system.name": "aws-api", "rpc.method": "SQS/SendMessage"})):
        telemetry.clear()
        tracer = _aws_status._AwsTracerProvider(telemetry.provider, mode).get_tracer("t")
        with pytest.raises(OSError):
            with tracer.start_as_current_span("x", attributes=start):
                raise OSError("x")
        record = telemetry.check(fails=True, record=True)
        assert {k: v for k, v in record.items() if k.startswith("rpc.")} == expected


def test_attributes_are_bounded_and_not_the_applications():
    class Error(Exception):
        response = {"Error": {"Code": "x" * 10_000}, "ResponseMetadata": {"HTTPStatusCode": 10**9, "RequestId": "r" * 10_000}}

    start = {"rpc.system": "aws-api", "error.type": "mine", "aws.request_id": "mine", "other": "mine"}
    assert _aws_status.aws_record_attributes(start, Error()) == {"rpc.system": "aws-api", "error.type": "Error"}
    assert _aws_status.aws_record_attributes(None, None) == {"error.type": "_OTHER"}


def test_an_internal_failure_never_reaches_the_call(monkeypatch, caplog, telemetry):
    def boom(*_a, **_k):
        raise LookupError("secret-text")

    _diag._reset()
    tracer = _aws_status._AwsTracerProvider(telemetry.provider).get_tracer("t")
    monkeypatch.setattr(_aws_status, "aws_record_attributes", boom)
    for _ in range(2):
        with pytest.raises(OSError, match="mine"):
            with tracer.start_as_current_span("x"):
                raise OSError("mine")
    assert [r["body"] for r in telemetry.records] == ["mine", "mine"]
    warnings = [r.getMessage() for r in caplog.records if r.name == _call_failure._log.name]
    assert len(warnings) == 1 and "LookupError" in warnings[0] and "secret-text" not in warnings[0]
    _diag._reset()


VECTORS = [
    ("The specified key does not exist.",) * 2,
    ("The security token included in the request is invalid.",) * 2,
    ("Signature expired: 20261208T000000Z is now earlier than 20261208T001500Z",) * 2,
    ("token: \"98765\", near: \"= 98765\"",) * 2,
    ("Could not connect to \"https://b.example.com/k?X-Amz-Credential=s3&X-Amz-Signature=s3&x=1\"",
     "Could not connect to \"https://b.example.com/k?X-Amz-Credential=REDACTED&X-Amz-Signature=REDACTED&x=1\""),
    ("https://b.example.com/k?X%2DAmz%2DSignature=s3&x=1", "https://b.example.com/k?X%2DAmz%2DSignature=REDACTED&x=1"),
    ("x-amz-date:1\nx-amz-security-token:s3/s3+s3==\nhost", "x-amz-date:1\nx-amz-security-token:REDACTED\nhost"),
    ("x-amz-security-token:s3==\\nhost", "x-amz-security-token:REDACTED\\nhost"),
    ("Authorization=AWS4-HMAC-SHA256 Credential=s3/x, SignedHeaders=host, Signature=s3", "Authorization=REDACTED"),
    ("header 'AWS4-HMAC-SHA256 Credential=s3/x, Signature=s3'", "header 'AWS4-HMAC-SHA256 Credential=REDACTED, Signature=REDACTED'"),
    ("{\"SecretAccessKey\": \"s3\", \"SessionToken\":\"s3\"}", "{\"SecretAccessKey\": \"REDACTED\", \"SessionToken\":\"REDACTED\"}"),
    (r'{\"SecretAccessKey\": \"s3\", \"SessionToken\":\"s3\"}', r'{\"SecretAccessKey\": \"REDACTED\", \"SessionToken\":\"REDACTED\"}'),
    (r'{\\\"SecretAccessKey\\\":\\\"s3\\\"}', r'{\\\"SecretAccessKey\\\":\\\"REDACTED\\\"}'),
    ("<SecretAccessKey>s3</SecretAccessKey><ns:SessionToken a=\"1\">s3 s3",
     "<SecretAccessKey>REDACTED</SecretAccessKey><ns:SessionToken a=\"1\">REDACTED"),
    ("invalid XML received. Further retries may succeed:\nb'<a>s3</a>'", "invalid XML received. Further retries may succeed: (not shown)"),
    ("Unexpected token 's', \"s3 \"s3\"\" is not valid JSON", "Unexpected token 's', \"?\" is not valid JSON"),
    ("proxy http://user:s3@s3@proxy.example.com:3128", "proxy http://REDACTED@proxy.example.com:3128"),
    ("https://example.com/?a?X-Amz-Signature=s3", "https://example.com/?a?X-Amz-Signature=REDACTED"),
    ("aws-secret-access-key=s3 aws-session-token: s3",
     "aws-secret-access-key=REDACTED aws-session-token: REDACTED"),
    ("the secret access key: s3, the session token = s3",
     "the secret access key: REDACTED, the session token = REDACTED"),
    ("{&quot;SecretAccessKey&quot;:&quot;s3&quot;,&#34;SessionToken&#34;: &#34;s3&#34;}",
     "{&quot;SecretAccessKey&quot;:&quot;REDACTED&quot;,&#34;SessionToken&#34;: &#34;REDACTED&#34;}"),
    ("key ASIAEXAMPLEFAKEKEY02 is not valid", "key REDACTED is not valid"),
    ("proxy http://user:s3@proxy.example.com:3128", "proxy http://REDACTED@proxy.example.com:3128"),
    ("x?%zz=1&amp;Signature=s3", "x?%zz=1&amp;Signature=REDACTED"),
    ("", ""),
]


@pytest.mark.parametrize(("text", "expected"), VECTORS)
def test_safe_text(text, expected):
    assert safe_aws_text(text) == expected


def test_the_text_is_bounded():
    long = safe_aws_text("x" * 1_000_000)
    assert len(long) == MAX_TEXT + len(CUT_MARKER)


@pytest.mark.parametrize("clean", [safe_aws_text, safe_redis_text])
@pytest.mark.parametrize("limit", [MAX_TEXT, MAX_SCAN])
def test_a_url_across_a_limit_keeps_no_password(clean, limit):
    for filler in ("a" * (limit - 25), "Signature=" + "a" * (limit - 35)):
        assert "s3cr3t" not in clean(f"{filler} https://user:s3cr3tpassword@example.com/")
    # A quoted body is dropped although the words that tell it are past the limit.
    assert "s3cr3t" not in clean('Unexpected token, "' + "s3cr3t " * (MAX_TEXT // 4) + '" is not valid JSON')


def test_the_text_rules_take_linear_time():
    started = time.perf_counter()
    for unit in ('"', "?a", "&a=", "://", "<SessionToken ", "SessionToken\\", "authorization "):
        safe_aws_text(unit * MAX_SCAN)
    assert time.perf_counter() - started < 0.5
