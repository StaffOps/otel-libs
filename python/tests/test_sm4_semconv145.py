"""Semantic conventions v1.45 in Python (specs/semconv-v1.45 SV1 to SV4; tasks SM2 Python part, SM4).

gRPC: ``rpc.status_code`` (the code the peer sees, not contrib's start
placeholder), ``rpc.system.name`` and the server peer keys next to the 0.2.x
keys, and what ``rpc`` and ``rpc/dup`` change; the failure records (ADR-014)
read the same code in every mode. AWS: ``messaging.system.name`` next to
``messaging.system``, contrib's older keys replaced. SQLAlchemy: one name per
pool on both contrib generations. ``/metrics``: colliding labels in key order.
The logs modules under their 1.46 and their former names.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import subprocess
import sys
import time
from concurrent import futures

import pytest
from opentelemetry import metrics, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode
from test_a27_aws import aws_fake  # noqa: F401 - fixture

from staffops_otel_helper import TelemetryOptions, _aws_status, _grpc_status, _otel_logs, _sdk_log_mask, setup_telemetry
from staffops_otel_helper._semconv import MODE_BOTH, MODE_CURRENT, MODE_DEFAULT, opt_in_mode
from staffops_otel_helper.processors import GrpcSpanNameProcessor

OPT_IN = "OTEL_SEMCONV_STABILITY_OPT_IN"
LEGACY_RPC = ("rpc.system", "rpc.service", "rpc.grpc.status_code")
LEGACY_PEER = ("net.peer.ip", "net.peer.port", "net.peer.name", "rpc.user_agent")


# ------------------------------------------------------------------- the opt-in variable (SV-D3)

@pytest.mark.parametrize("category", ["rpc", "messaging"])
@pytest.mark.parametrize("value, want", [
    # The table of .NET SemconvKeyRulesTests.Opt_In_Mode_Of_A_Category and Go TestMessagingSystemModes.
    (None, MODE_DEFAULT), ("", MODE_DEFAULT), ("http,database", MODE_DEFAULT), ("@x,@/dupx,x/@", MODE_DEFAULT),
    ("@/old", MODE_DEFAULT), ("@", MODE_CURRENT), (" http ,\t@ ", MODE_CURRENT), ("http, @^ ", MODE_CURRENT),
    ("\v@\f\r\n", MODE_CURRENT), (",,@,", MODE_CURRENT), ("@ /dup", MODE_DEFAULT), (" @", MODE_DEFAULT),
    ("@/dup", MODE_BOTH), ("@,@^/DUP", MODE_BOTH), ("@/dup,@", MODE_BOTH), ("@ , @/dup\t", MODE_BOTH),
])
def test_opt_in_mode(monkeypatch, category, value, want):
    """SV2, SV3: ``@`` is the category, ``@^`` the category in capitals; read from the value and the environment."""
    if value is None:
        monkeypatch.delenv(OPT_IN, raising=False)
        text = None
    else:
        text = value.replace("@^", category.upper()).replace("@", category)
        assert opt_in_mode(category, text) == want
        monkeypatch.setenv(OPT_IN, text)
    assert opt_in_mode(category) == want
    if category == "messaging":
        assert _aws_status.legacy_messaging_enabled() is (want != MODE_CURRENT)
    else:
        assert _aws_status.rpc_mode() == {MODE_DEFAULT: "legacy", MODE_CURRENT: "rpc", MODE_BOTH: "rpc/dup"}[want]


# ---------------------------------------------------------------------- gRPC: attribute mapping

_CONTRIB_SERVER = {"rpc.system": "grpc", "rpc.grpc.status_code": 0, "rpc.service": "a.B", "rpc.method": "C",
                   "rpc.user_agent": "grpc-python/1", "net.peer.ip": "[::1]", "net.peer.port": "57284",
                   "net.peer.name": "localhost"}


@pytest.mark.parametrize("mode, method, legacy", [
    (MODE_DEFAULT, "C", True), (MODE_CURRENT, "a.B/C", False), (MODE_BOTH, "a.B/C", True)])
def test_start_attributes(mode, method, legacy):
    """SV2: the v1.45 keys in every mode, the 0.2.x ones by the mode; no status before the call ends."""
    got = _grpc_status.start_attributes(_CONTRIB_SERVER, mode, True)
    assert got["rpc.system.name"] == "grpc" and got["rpc.method"] == method
    assert got["network.peer.address"] == "::1" and got["user_agent.original"] == "grpc-python/1"
    assert got["network.peer.port"] == 57284 and type(got["network.peer.port"]) is int
    assert "rpc.status_code" not in got
    for key in (*LEGACY_RPC, *LEGACY_PEER):
        assert (got.get(key) == _CONTRIB_SERVER[key]) if legacy else (key not in got), key
    assert _CONTRIB_SERVER["rpc.method"] == "C", "the caller's mapping is not changed"


def test_start_attributes_odd_input():
    base = {"rpc.system": "grpc"}
    for attrs, absent in (({**base, "net.peer.ip": "10.0.0.1", "net.peer.port": "x"}, "network.peer.port"),
                          ({**base, "net.peer.port": "1"}, "network.peer.port"),
                          ({**base, "rpc.user_agent": 5}, "user_agent.original")):
        assert absent not in _grpc_status.start_attributes(attrs, MODE_BOTH, True)
    assert "network.peer.address" not in _grpc_status.start_attributes(
        {**base, "net.peer.ip": "10.0.0.1"}, MODE_DEFAULT, False), "only SERVER spans"
    other = {"rpc.system": "aws-api", "rpc.service": "SQS"}
    assert _grpc_status.start_attributes(other, MODE_CURRENT, True) is other
    assert _grpc_status.start_attributes(None, MODE_CURRENT, True) is None


@pytest.mark.parametrize("code, want", [
    (0, "OK"), (5, "NOT_FOUND"), (16, "UNAUTHENTICATED"), (17, "17"), (-1, None), (True, None), ("5", None), (None, None)])
def test_status_name(code, want):  # as .NET GrpcSpanRules.NameOf
    assert _grpc_status.grpc_status_name(code) == want


def _wrapped(mode=MODE_DEFAULT):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(GrpcSpanNameProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return _grpc_status._GrpcErrorTypeTracerProvider(provider, mode).get_tracer("t"), exporter


@pytest.mark.parametrize("mode", [MODE_DEFAULT, MODE_CURRENT, MODE_BOTH])
def test_span_name_in_every_mode(mode):
    """The semconv name does not depend on the keys `rpc` mode leaves out; a method with a slash is kept whole."""
    tracer, exporter = _wrapped(mode)
    for method in ("C", "C/D"):
        tracer.start_span(f"/a.B/{method}", kind=SpanKind.CLIENT,
                          attributes={"rpc.system": "grpc", "rpc.service": "a.B", "rpc.method": method}).end()
    tracer.start_span("own", attributes={"rpc.system.name": "grpc", "rpc.method": "a.B/C"}).end()
    tracer.start_span("/own", attributes={"rpc.system.name": "grpc", "rpc.method": "own"}).end()
    tracer.start_span("/own", attributes={"rpc.system.name": "grpc", "rpc.method": 1}).end()
    assert [s.name for s in exporter.get_finished_spans()] == ["a.B/C", "a.B/C/D", "own", "/own", "/own"]


def test_the_applications_status_and_keys_are_kept():
    """`rpc` mode leaves out what contrib writes, not an attribute the application sets on the span."""
    tracer, exporter = _wrapped(MODE_CURRENT)
    with tracer.start_as_current_span("/a.B/C", kind=SpanKind.SERVER, attributes=_CONTRIB_SERVER) as span:
        span.set_attribute("rpc.service", "mine")
        span.set_attributes({"rpc.status_code": "ABORTED", "app.key": 1})
    attrs = exporter.get_finished_spans()[0].attributes
    assert (attrs["rpc.service"], attrs["rpc.status_code"], attrs["app.key"]) == ("mine", "ABORTED", 1)


# ---------------------------------------------------------------- gRPC: real sync and aio calls

_SERVICE = "sm4.v1.Svc"


class _RichStatus:  # what grpc_status.rpc_status.to_status() returns (grpc.Status)
    def __init__(self, code):
        self.code, self.details, self.trailing_metadata = code, "rich details", ()


def _sync_handlers(grpc):
    class RichStatus(_RichStatus, grpc.Status):
        pass

    def unary(request, context):
        if request == b"raise":
            raise ValueError("boom")
        if request == b"set_code_raise":
            context.set_code(grpc.StatusCode.NOT_FOUND)
            raise ValueError("boom")
        if request == b"set_code":
            context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
        if request in (b"abort_NOT_FOUND", b"abort_INTERNAL"):
            context.abort(grpc.StatusCode[request.decode()[6:]], "details")
        if request.startswith(b"rich_"):
            context.abort_with_status(RichStatus(grpc.StatusCode[request.decode()[5:]]))
        if request == b"caught_rich":
            try:
                context.abort_with_status(RichStatus(grpc.StatusCode.INTERNAL))
            except Exception:  # noqa: BLE001 - grpcio's own exception: the call still ends INTERNAL
                return b"ok"
        if request == b"described":
            trace.get_current_span().set_status(Status(StatusCode.ERROR, "described by the application"))
        if request == b"attribute_raise":
            trace.get_current_span().set_attribute("rpc.status_code", "NOT_FOUND")
            raise ValueError("boom")
        return b"ok"

    def stream(request, context):
        for _ in range(50 if request == b"many" else 2):
            yield b"x"
            time.sleep(0.01)
        if request == b"raise":
            raise ValueError("boom")

    return grpc.method_handlers_generic_handler(_SERVICE, {
        "Unary": grpc.unary_unary_rpc_method_handler(unary),
        "Stream": grpc.unary_stream_rpc_method_handler(stream)})


def _wait(exporter, count):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(exporter.get_finished_spans()) < count:
        time.sleep(0.02)
    spans = {s.kind.name: s for s in exporter.get_finished_spans()}
    assert len(spans) == count, spans
    return spans


class _Env:
    """A helper set up with one opt-in value, and a real grpcio server and channel."""

    def __init__(self, monkeypatch, opt_in, sampler=None):
        self.grpc = pytest.importorskip("grpc")
        if opt_in is not None:
            monkeypatch.setenv(OPT_IN, opt_in)
        if sampler is not None:
            monkeypatch.setenv("OTEL_TRACES_SAMPLER", sampler)
        setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
        self.exporter = InMemorySpanExporter()
        trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(self.exporter))
        self.server = self.grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        self.server.add_generic_rpc_handlers((_sync_handlers(self.grpc),))
        port = self.server.add_insecure_port("127.0.0.1:0")
        self.server.start()
        self.channel = self.grpc.insecure_channel(f"127.0.0.1:{port}")

    def unary(self, request):
        """(the code the client received, {kind: span})"""
        self.exporter.clear()
        try:
            self.channel.unary_unary(f"/{_SERVICE}/Unary")(request, timeout=5)
            return "OK", _wait(self.exporter, 2)
        except self.grpc.RpcError as e:
            return e.code().name, _wait(self.exporter, 2)

    def close(self):
        self.channel.close()
        self.server.stop(0.2).wait()


@pytest.fixture()
def grpc_env(monkeypatch):
    envs = []

    def make(opt_in=None, sampler=None):
        envs.append(_Env(monkeypatch, opt_in, sampler))
        return envs[-1]

    yield make
    for env in envs:
        env.close()


@pytest.fixture()
def failure_records():
    records = []

    class Handler(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler, log = Handler(), logging.getLogger("staffops_otel_helper.failure")
    log.addHandler(handler)
    yield records
    log.removeHandler(handler)


@pytest.mark.parametrize("opt_in, method, legacy", [
    (None, "Unary", True), ("http,rpc", f"{_SERVICE}/Unary", False), ("http, RPC/dup ,rpc", f"{_SERVICE}/Unary", True)])
def test_grpc_modes_on_real_calls(grpc_env, opt_in, method, legacy):
    """SV2, OK and failed calls, both kinds."""
    env = grpc_env(opt_in)
    for request, status, number in ((b"ok", "OK", 0), (b"abort_NOT_FOUND", "NOT_FOUND", 5)):
        code, spans = env.unary(request)
        assert code == status
        for kind, span in spans.items():
            attrs = span.attributes
            assert span.name == f"{_SERVICE}/Unary", kind
            assert attrs["rpc.status_code"] == status and attrs["rpc.system.name"] == "grpc", kind
            assert attrs["rpc.method"] == method, kind
            assert "rpc.response.status_code" not in attrs
            want = {"rpc.system": "grpc", "rpc.service": _SERVICE, "rpc.grpc.status_code": number} if legacy else {}
            assert {k: attrs[k] for k in LEGACY_RPC if k in attrs} == want, kind
        server = spans["SERVER"].attributes
        assert server["network.peer.address"] in ("127.0.0.1", "::1") and type(server["network.peer.port"]) is int
        assert "grpc-python" in server["user_agent.original"]
        assert [k in server for k in LEGACY_PEER] == [legacy] * 4
        assert spans["CLIENT"].attributes.get("error.type") == (None if status == "OK" else status)


@pytest.mark.parametrize("opt_in", [None, "http,rpc"])
@pytest.mark.parametrize("request_, status", [
    (b"raise", "UNKNOWN"),                  # contrib leaves its start value, OK
    (b"set_code_raise", "NOT_FOUND"),       # grpcio sends the code the handler had set
    (b"set_code", "RESOURCE_EXHAUSTED"),
    (b"rich_NOT_FOUND", "NOT_FOUND"),       # contrib does not see abort_with_status
    (b"rich_INTERNAL", "INTERNAL"),
])
def test_server_status_is_what_the_peer_receives(grpc_env, opt_in, request_, status):
    code, spans = grpc_env(opt_in).unary(request_)
    assert code == status
    assert spans["SERVER"].attributes["rpc.status_code"] == spans["CLIENT"].attributes["rpc.status_code"] == status
    failed = status in _SERVER_ERRORS
    assert (spans["SERVER"].status.status_code is StatusCode.ERROR) is failed
    assert spans["SERVER"].attributes.get("error.type") == (status if failed else None)


def test_server_error_follows_the_call_not_the_applications_attribute(grpc_env):
    """A68: the handler wrote rpc.status_code=NOT_FOUND itself and raised: the call ended UNKNOWN."""
    code, spans = grpc_env().unary(b"attribute_raise")
    server = spans["SERVER"]
    assert code == "UNKNOWN" and server.attributes["rpc.status_code"] == "NOT_FOUND"
    assert server.status.status_code is StatusCode.ERROR and server.attributes["error.type"] == "UNKNOWN"


_SERVER_ERRORS = ("UNKNOWN", "DEADLINE_EXCEEDED", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS")
SHAPES = ("unary_unary", "stream_unary", "unary_stream", "stream_stream")


def _serialize(response):
    if not isinstance(response, bytes):
        raise TypeError("not bytes")
    return response


def _shape_handlers(grpc, behaviors):
    return grpc.method_handlers_generic_handler(_SERVICE, {
        shape: getattr(grpc, f"{shape}_rpc_method_handler")(behaviors[shape.endswith("stream")],
                                                            response_serializer=_serialize) for shape in SHAPES})


def _check_shape(exporter_spans, records, label, received, key):
    """The SERVER span against the code the client received; the record, if any, says the same as the span."""
    (server,) = [s for s in exporter_spans if s.kind is SpanKind.SERVER]
    want = received if key else None
    assert server.attributes.get("rpc.status_code") == want, (label, received)
    # D16, A68: ERROR with the code name for a server-error code, however the handler failed.
    failed = want in _SERVER_ERRORS
    assert (server.status.status_code is StatusCode.ERROR) is failed, (label, received)
    assert server.attributes.get("error.type") == (want if failed else None), (label, received)
    assert server.status.description is None, label
    for record in records:
        assert vars(record)["rpc.status_code"] == want, label


@pytest.fixture()
def quiet_grpc():
    """grpcio logs the failures below; caplog would keep their tracebacks, and with them the response generator."""
    log = logging.getLogger("grpc")
    level = log.level
    log.setLevel(logging.CRITICAL + 1)
    yield
    log.setLevel(level)


# request -> (is the status known at the end of the span?)
_SHAPE_CASES = {
    b"ok": True, b"ok_raise": True, b"abort_ok": True, b"rich_ok": True, b"nf_raise": True, b"unserializable": False}


@pytest.mark.parametrize("sampler", [None, "always_off"])
@pytest.mark.parametrize("shape", SHAPES)
def test_sync_server_status_in_every_shape(quiet_grpc, monkeypatch, failure_records, shape, sampler):
    """The status grpcio ends the call with. `set_code(OK)` then a raise really is OK on a sync server; `abort(OK)` is not."""
    env = _Env(monkeypatch, None, sampler)
    grpc = env.grpc

    class RichOk(grpc.Status):
        code, details, trailing_metadata = grpc.StatusCode.OK, "d", ()

    def unary(request, context):
        request = request if isinstance(request, bytes) else b"".join(request)
        if request == b"ok_raise":
            context.set_code(grpc.StatusCode.OK)
            raise ValueError("boom")
        if request == b"nf_raise":
            context.set_code(grpc.StatusCode.NOT_FOUND)
            raise ValueError("boom")
        if request == b"abort_ok":
            context.abort(grpc.StatusCode.OK, "d")
        if request == b"rich_ok":
            context.abort_with_status(RichOk())
        return 12 if request == b"unserializable" else b"ok"

    def stream(request, context):
        yield b"first"
        yield unary(request, context)

    server = grpc.server(futures.ThreadPoolExecutor(4))
    server.add_generic_rpc_handlers((_shape_handlers(grpc, (unary, stream)),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    received = {}
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            for request, known in _SHAPE_CASES.items():
                env.exporter.clear()
                failure_records.clear()
                try:
                    out = getattr(channel, shape)(f"/{_SERVICE}/{shape}")(
                        iter([request]) if shape.startswith("stream") else request, timeout=5)
                    list(out) if shape.endswith("stream") else out
                    received[request] = "OK"
                except grpc.RpcError as e:
                    received[request] = e.code().name
                if sampler is None:
                    spans = list(_wait(env.exporter, 2).values())
                    if request == b"unserializable" and shape.endswith("unary"):
                        continue  # the documented gap: the response is serialized after the span ended
                    _check_shape(spans, failure_records, request, received[request], known)
                else:
                    deadline = time.monotonic() + (5 if request in (b"ok_raise", b"abort_ok", b"rich_ok") else 0.1)
                    while time.monotonic() < deadline and not failure_records:
                        time.sleep(0.01)
                    assert [vars(r)["rpc.status_code"] for r in failure_records] == (
                        [received[request]] if request in (b"ok_raise", b"abort_ok", b"rich_ok") else []), request
    finally:
        server.stop(0.2).wait()
        env.close()
    assert received == {b"ok": "OK", b"ok_raise": "OK", b"abort_ok": "UNKNOWN", b"rich_ok": "UNKNOWN",
                        b"nf_raise": "NOT_FOUND", b"unserializable": "INTERNAL"}


@pytest.mark.parametrize("shape", SHAPES)
def test_aio_server_status_in_every_shape(quiet_grpc, failure_records, shape):
    """`set_code(OK)` then a raise is UNKNOWN on an aio server; a second abort does not change the first one's status."""
    grpc = pytest.importorskip("grpc")
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))

    async def unary(request, context):
        request = request if isinstance(request, bytes) else b"".join([r async for r in request])
        if request == b"ok_raise":
            context.set_code(grpc.StatusCode.OK)
            raise ValueError("boom")
        if request == b"nf_raise":
            context.set_code(grpc.StatusCode.NOT_FOUND)
            raise ValueError("boom")
        if request == b"abort_twice":
            try:
                await context.abort(grpc.StatusCode.INTERNAL, "first")
            except Exception:  # noqa: BLE001 - grpcio's AbortError
                await context.abort(grpc.StatusCode.NOT_FOUND, "second")
        return 12 if request == b"unserializable" else b"ok"

    async def stream(request, context):
        yield b"first"
        yield await unary(request, context)

    received = {}

    async def run():
        server = grpc.aio.server()
        server.add_generic_rpc_handlers((_shape_handlers(grpc, (unary, stream)),))
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            for request in (b"ok", b"ok_raise", b"nf_raise", b"abort_twice", b"unserializable"):
                exporter.clear()
                failure_records.clear()
                try:
                    call = getattr(channel, shape)(f"/{_SERVICE}/{shape}")(
                        iter([request]) if shape.startswith("stream") else request, timeout=5)
                    if shape.endswith("stream"):
                        async for _ in call:
                            pass
                    else:
                        await call
                    received[request] = "OK"
                except grpc.aio.AioRpcError as e:
                    received[request] = e.code().name
                for _ in range(250):
                    if len(exporter.get_finished_spans()) >= 2:
                        break
                    await asyncio.sleep(0.02)
                if request == b"unserializable" and shape.endswith("unary"):
                    continue  # the documented gap
                _check_shape(exporter.get_finished_spans(), failure_records, request, received[request],
                             request != b"unserializable")
                assert len(failure_records) == (request in (b"ok_raise", b"abort_twice")), request
        await server.stop(0.2)

    asyncio.run(run())
    assert received == {b"ok": "OK", b"ok_raise": "UNKNOWN", b"nf_raise": "NOT_FOUND", b"abort_twice": "INTERNAL",
                        b"unserializable": "UNKNOWN"}


def test_stream_statuses(grpc_env):
    env = grpc_env()
    call = env.channel.unary_stream(f"/{_SERVICE}/Stream")
    assert list(call(b"two", timeout=5)) == [b"x", b"x"]
    assert {k: s.attributes["rpc.status_code"] for k, s in _wait(env.exporter, 2).items()} == {
        "CLIENT": "OK", "SERVER": "OK"}
    env.exporter.clear()
    with pytest.raises(env.grpc.RpcError):
        list(call(b"raise", timeout=5))
    assert {k: s.attributes["rpc.status_code"] for k, s in _wait(env.exporter, 2).items()} == {
        "CLIENT": "UNKNOWN", "SERVER": "UNKNOWN"}
    env.exporter.clear()
    responses = call(b"many", timeout=5)
    next(responses)
    responses.close()  # the application stops reading: the call is cancelled, not OK
    client = _wait_kind(env.exporter, "CLIENT")
    assert client.attributes["rpc.status_code"] == "CANCELLED"
    assert client.status.status_code is StatusCode.UNSET and "error.type" not in client.attributes
    assert _wait_kind(env.exporter, "SERVER").attributes["rpc.status_code"] == "CANCELLED"


def _wait_kind(exporter, kind):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        for span in exporter.get_finished_spans():
            if span.kind.name == kind:
                return span
        time.sleep(0.02)
    raise AssertionError(exporter.get_finished_spans())


def test_a_local_client_failure_has_no_grpc_status(grpc_env):
    """A closed channel: grpcio raises ValueError, no call was made and no status exists (never "OK")."""
    env = grpc_env()
    env.channel.close()
    with pytest.raises(ValueError):
        env.channel.unary_unary(f"/{_SERVICE}/Unary")(b"ok", timeout=5)
    (span,) = env.exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR and span.attributes["error.type"] == "_OTHER"
    assert "rpc.status_code" not in span.attributes


@pytest.mark.parametrize("handled", [asyncio.CancelledError, GeneratorExit, ValueError])
def test_a_call_made_while_an_exception_is_handled_keeps_its_own_status(grpc_env, handled):
    env = grpc_env()
    call = env.channel.unary_stream(f"/{_SERVICE}/Stream")
    try:
        raise handled()
    except handled:
        code, spans = env.unary(b"ok")
        assert code == "OK" and {s.attributes["rpc.status_code"] for s in spans.values()} == {"OK"}
        env.exporter.clear()
        assert len(list(call(b"two", timeout=5))) == 2
        assert {s.attributes["rpc.status_code"] for s in _wait(env.exporter, 2).values()} == {"OK"}


def test_aio_statuses(monkeypatch):
    grpc = pytest.importorskip("grpc")
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    results = {}

    async def unary(request, context):
        if request == b"raise":
            raise ValueError("boom")
        if request == b"abort":
            await context.abort(grpc.StatusCode.NOT_FOUND, "details")
        return b"ok"

    async def stream(request, context):
        for _ in range(500 if request == b"many" else 2):
            yield b"x"
            await asyncio.sleep(0.01)

    async def spans(count):
        for _ in range(250):
            if len(exporter.get_finished_spans()) >= count:
                break
            await asyncio.sleep(0.02)
        out = {s.kind.name: s.attributes.get("rpc.status_code") for s in exporter.get_finished_spans()}
        exporter.clear()
        return out

    async def run():
        server = grpc.aio.server()
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(_SERVICE, {
            "Unary": grpc.unary_unary_rpc_method_handler(unary),
            "Stream": grpc.unary_stream_rpc_method_handler(stream)}),))
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            for request in (b"ok", b"raise", b"abort"):
                try:
                    await channel.unary_unary(f"/{_SERVICE}/Unary")(request, timeout=5)
                except grpc.aio.AioRpcError:
                    pass
                results[request] = await spans(2)
            call = channel.unary_stream(f"/{_SERVICE}/Stream")
            assert [r async for r in call(b"two", timeout=5)] == [b"x", b"x"]
            results[b"stream"] = await spans(2)

            async def read():
                async for _ in call(b"many", timeout=10):
                    started.set()

            started = asyncio.Event()
            task = asyncio.ensure_future(read())
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            results[b"cancelled"] = await spans(2)
        await server.stop(0.2)

    asyncio.run(run())
    assert results[b"ok"] == results[b"stream"] == {"CLIENT": "OK", "SERVER": "OK"}
    assert results[b"raise"] == {"CLIENT": "UNKNOWN", "SERVER": "UNKNOWN"}
    assert results[b"abort"] == {"CLIENT": "NOT_FOUND", "SERVER": "NOT_FOUND"}
    assert results[b"cancelled"] == {"CLIENT": "CANCELLED", "SERVER": "CANCELLED"}


# ------------------------------------------------------------- the failure record (ADR-014, D16)

@pytest.mark.parametrize("sampler", [None, "always_off"])
@pytest.mark.parametrize("opt_in", [None, "http,rpc", "http,rpc/dup"])
def test_server_records_in_every_mode(grpc_env, failure_records, opt_in, sampler):
    """SV2 last bullet: which calls write a record, and its code, do not depend on the keys on the span."""
    env = grpc_env(opt_in, sampler)
    call = env.channel.unary_unary(f"/{_SERVICE}/Unary")
    for request, status, message in (
            (b"abort_INTERNAL", "INTERNAL", "StatusCode.INTERNAL:details"), (b"raise", "UNKNOWN", "boom"), (b"rich_INTERNAL", "INTERNAL", "StatusCode.INTERNAL:rich details"),
            (b"caught_rich", "INTERNAL", "StatusCode.INTERNAL:rich details"),
            (b"abort_NOT_FOUND", None, None), (b"rich_NOT_FOUND", None, None), (b"ok", None, None)):
        failure_records.clear()
        try:
            call(request, timeout=5)
        except env.grpc.RpcError:
            pass
        deadline = time.monotonic() + (5 if status else 0.2)
        while time.monotonic() < deadline and not failure_records:
            time.sleep(0.01)
        if status is None:
            assert failure_records == [], request
            continue
        (record,) = failure_records
        attrs = vars(record)
        assert attrs["rpc.status_code"] == attrs["error.type"] == status, request
        assert attrs["rpc.system.name"] == "grpc"
        assert attrs["exception.message"] == record.getMessage() == message, request
        assert ("rpc.service" in attrs) is (opt_in != "http,rpc")
        assert "rpc.grpc.status_code" not in attrs or opt_in != "http,rpc"


@pytest.mark.parametrize("opt_in", [None, "http,rpc"])
@pytest.mark.parametrize("request_, message, status", [
    (b"described", "described by the application", "OK"),  # the description leaves the span: it must reach the log
    (b"attribute_raise", "boom", "NOT_FOUND"),             # an application attribute does not hide the exception
])
def test_no_detail_is_lost(grpc_env, failure_records, opt_in, request_, message, status):
    _, spans = grpc_env(opt_in).unary(request_)
    assert spans["SERVER"].status.description is None
    (record,) = failure_records
    assert vars(record)["exception.message"] == message and vars(record)["error.type"] == "UNKNOWN"
    assert vars(record)["rpc.status_code"] == spans["SERVER"].attributes["rpc.status_code"] == status


def test_servicer_context_patch(monkeypatch, caplog):
    pytest.importorskip("grpc")
    from opentelemetry.instrumentation.grpc import _aio_server, _server

    assert _grpc_status.patch_servicer_contexts() is True
    patched = _server._OpenTelemetryServicerContext.__init__, _aio_server._OpenTelemetryAioServicerContext.__init__
    assert _grpc_status.patch_servicer_contexts() is True
    assert patched == (_server._OpenTelemetryServicerContext.__init__,
                       _aio_server._OpenTelemetryAioServicerContext.__init__), "patched once"
    _server._OpenTelemetryServicerContext(object(), trace.INVALID_SPAN)  # a span that is not the helper's
    monkeypatch.delattr(_server, "_OpenTelemetryServicerContext")
    with caplog.at_level("WARNING", logger="staffops_otel_helper"):
        assert _grpc_status.patch_servicer_contexts() is False
    assert caplog.text.count("abort_with_status() is reported as UNKNOWN") == 1


def test_call_without_a_servicer_context():
    """Another contrib or grpcio layout: the reported code, never an invented status."""
    call = _grpc_status._Call(server=True)
    assert call.status(None) == "OK" and call.status(ValueError()) == "UNKNOWN" and call.details() == ""
    assert call.status(GeneratorExit()) is None, "not known to be cancelled"
    call.reported = 0
    assert call.status(ValueError()) == "UNKNOWN"
    call.reported = 5
    assert call.status(ValueError()) == call.status(None) == "NOT_FOUND"


@pytest.mark.parametrize("answer", ["nonsense", None, 1.5, True, object()])
def test_an_unusable_context_code_falls_back_to_the_reported_one(answer):
    class Context:
        def code(self):
            return answer

    call = _grpc_status._Call(server=True)
    call.context, call.reported = Context(), 13
    assert call.status(None) == "INTERNAL"


# ------------------------------------------------- spans that are not the helper's to change (_spans)

_NOOP_SCRIPT = """
import asyncio, logging, os, sys
from concurrent import futures
import grpc
from opentelemetry import trace
kind, noop = sys.argv[1], sys.argv[2]
if noop == "provider":
    trace.set_tracer_provider(trace.NoOpTracerProvider())
from staffops_otel_helper import TelemetryOptions, setup_telemetry
from staffops_otel_helper.ext.sql import instrument_sql
from staffops_otel_helper.ext.redis import instrument_redis
from staffops_otel_helper.ext.aws import instrument_aws
instrument_sql(), instrument_redis(), instrument_aws()
setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
logging.getLogger("grpc").setLevel(100)
N, results = 1100, []
def sync():
    s = grpc.server(futures.ThreadPoolExecutor(4))
    s.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
        "p.S", {"U": grpc.unary_unary_rpc_method_handler(lambda r, c: r)}),))
    port = s.add_insecure_port("127.0.0.1:0"); s.start()
    with grpc.insecure_channel(f"127.0.0.1:{port}") as ch:
        call = ch.unary_unary("/p.S/U")
        for _ in range(N):
            results.append(call(b"ok", timeout=10))
    s.stop(0)
async def aio():
    async def h(r, c):
        return r
    s = grpc.aio.server()
    s.add_generic_rpc_handlers((grpc.method_handlers_generic_handler("p.S", {"U": grpc.unary_unary_rpc_method_handler(h)}),))
    port = s.add_insecure_port("127.0.0.1:0"); await s.start()
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as ch:
        for _ in range(N):
            results.append(await ch.unary_unary("/p.S/U")(b"ok", timeout=10))
    await s.stop(0)
def sql():
    import sqlalchemy
    with sqlalchemy.create_engine("sqlite://").connect() as c:
        for _ in range(N):
            results.append(c.execute(sqlalchemy.text("SELECT 1")).scalar())
def redis():
    import redis
    client = redis.Redis(host="127.0.0.1", port=1, retry=None)
    for _ in range(N):
        try:
            client.get("k")
        except redis.exceptions.ConnectionError:
            results.append(1)
def aws():
    import botocore.session
    from botocore.config import Config
    client = botocore.session.get_session().create_client(
        "sqs", region_name="us-east-1", endpoint_url="http://127.0.0.1:1", aws_access_key_id="AKIAEXAMPLEFAKEKEY01",
        aws_secret_access_key="fake", config=Config(retries={"total_max_attempts": 1}))
    from botocore.exceptions import EndpointConnectionError
    for _ in range(N):
        try:
            client.list_queues()
        except EndpointConnectionError:
            results.append(1)
asyncio.run(aio()) if kind == "aio" else globals()[kind]()
print(len(results), sorted(vars(trace.INVALID_SPAN)))
"""


@pytest.mark.parametrize("noop", ["signal", "provider", "sdk"])
@pytest.mark.parametrize("kind", ["sync", "aio", "sql", "redis", "aws"])
def test_no_op_tracing_changes_no_shared_span(kind, noop):
    """1100 calls: more than the recursion limit, which wrapping the shared no-op span again on every call reaches."""
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "AWS_"))}
    env.update({"signal": {"OTEL_HELPER_DISABLED_SIGNALS": "traces"}, "sdk": {"OTEL_SDK_DISABLED": "true"},
                "provider": {}}[noop])
    out = subprocess.run([sys.executable, "-W", "ignore", "-c", _NOOP_SCRIPT, kind, noop], env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "1100 ['_context']"


def _wrapping_tracers(provider):
    from staffops_otel_helper import _db_status, _exception_detail

    inner = provider.get_tracer("t")
    return {"grpc": _grpc_status._GrpcErrorTypeTracer(inner), "aws": _aws_status._AwsTracer(inner),
            "sql": _db_status._ErrorDescriptionDroppingTracer(inner),
            "redis": _db_status._ErrorDescriptionDroppingTracer(inner, redis=True),
            "grpc server": _exception_detail._ExceptionDetailTracer(inner, "grpc"),
            "http server": _exception_detail._ExceptionDetailTracer(inner, "http"),
            "client": _exception_detail._ExceptionDetailTracer(inner, None)}


@pytest.mark.parametrize("name", ["grpc", "aws", "sql", "redis", "grpc server", "http server", "client"])
def test_a_wrapper_never_patches_the_current_non_recording_span(name):
    """A no-op tracer returns the non-recording span that is current: the caller's, shared by all calls below it."""
    tracer = _wrapping_tracers(trace.NoOpTracerProvider())[name]
    parent = trace.NonRecordingSpan(trace.SpanContext(1, 2, is_remote=True))
    for current in (parent, trace.INVALID_SPAN):
        before = dict(vars(current))
        with trace.use_span(current):
            for kind in (SpanKind.SERVER, SpanKind.CLIENT):
                span = tracer.start_span("x", kind=kind, attributes={"rpc.system": "grpc"})
                assert span.get_span_context() == current.get_span_context()
                span.set_attribute("a", 1)
                span.end()
                with tracer.start_as_current_span("x", kind=kind):
                    pass
        assert vars(current) == before, name


@pytest.mark.parametrize("name", ["grpc", "aws", "sql", "redis", "grpc server", "http server", "client"])
def test_a_foreign_non_recording_span_is_left_alone(name):
    class Foreign(trace.NonRecordingSpan):
        pass

    shared = Foreign(trace.SpanContext(1, 2, is_remote=False))

    class Provider(trace.NoOpTracerProvider):
        def get_tracer(self, *args, **kwargs):
            class Tracer(trace.NoOpTracer):
                def start_span(self, *a, **k):
                    return shared
            return Tracer()

    before = dict(vars(shared))
    assert _wrapping_tracers(Provider())[name].start_span("x", kind=SpanKind.SERVER) is shared
    assert vars(shared) == before


def test_an_unsampled_server_span_is_patched_once():
    """The span `_exception_detail` prepared may be patched; met again as the current span, it is another call's."""
    from staffops_otel_helper import _exception_detail

    span = _exception_detail.apply(trace.NonRecordingSpan(trace.SpanContext(1, 2, is_remote=False)), "grpc")
    tracer = _grpc_status._GrpcErrorTypeTracer(trace.NoOpTracer())
    assert _grpc_status._set_error_type_at_end(span, server=True) is span
    before = dict(vars(span))
    assert _grpc_status.CALL in before
    with trace.use_span(span, end_on_exit=False):
        tracer.start_span("x", kind=SpanKind.SERVER)
    assert vars(span) == before


_CONTAINED = {
    "status": "rpc.status_code is missing on gRPC spans",
    "error-type": "error.type is missing on failed gRPC spans",
    "context": "rpc.status_code of gRPC server spans may be wrong after abort_with_status()",
    "start": "rpc.system.name and the server peer keys are missing on gRPC spans",
    "wrap": "rpc.status_code and error.type are missing on gRPC spans",
    # A70: the attribute mapping of a span reads grpc_status_name too.
    "attributes": "a gRPC span keeps its attributes as the instrumentation wrote them",
}


@pytest.mark.parametrize("hostile_log", [False, True])
def test_a_failure_of_the_helper_does_not_fail_the_call(grpc_env, monkeypatch, caplog, hostile_log):
    """Everything the wrappers do on a call raises: the calls still answer, and each site says once what is missing."""
    def boom(*args, **kwargs):
        raise RecursionError("text-of-the-failure")

    def three_calls():
        return [env.unary(r)[0] for r in (b"ok", b"raise", b"abort_INTERNAL")]

    def lines():
        return [r.getMessage() for r in caplog.records if r.name == _grpc_status._log.name]

    def warning(site, error="RecursionError"):
        return f"[OtelHelper] {_CONTAINED[site]}: the helper failed on a gRPC call ({error}). The calls are not affected."

    env = grpc_env()
    caplog.clear()
    if hostile_log:  # an application's filter that raises: the warning must not reach the call either
        monkeypatch.setattr(_grpc_status._log, "filters", [boom])
    call_class = _grpc_status._Call
    for target in ("status", "details", "code"):
        monkeypatch.setattr(call_class, target, boom)
    monkeypatch.setattr(_grpc_status, "_set_error_type", boom)
    monkeypatch.setattr(_grpc_status, "grpc_status_name", boom)
    monkeypatch.setattr(_grpc_status, "start_attributes", boom)
    monkeypatch.setattr(_grpc_status, "_Call", lambda server: call_class(server))  # isinstance() raises TypeError
    for _ in range(2):
        assert three_calls() == ["OK", "UNKNOWN", "INTERNAL"]
    first = [warning("status"), warning("error-type"), warning("start"), warning("context", "TypeError"),
             warning("attributes")]
    assert sorted(lines()) == ([] if hostile_log else sorted(first))
    monkeypatch.setattr(_grpc_status, "_set_error_type_at_end", boom)
    for _ in range(2):
        assert three_calls() == ["OK", "UNKNOWN", "INTERNAL"]
    assert sorted(lines()) == ([] if hostile_log else sorted([*first, warning("wrap")]))
    assert not [r for r in caplog.records if r.name.startswith("staffops_otel_helper")
                and ("text-of-the-failure" in r.getMessage() or "isinstance" in r.getMessage() or
                     (r.name == _grpc_status._log.name and r.exc_info))]


# ------------------------------------------------------------------------------- AWS (SV3, SV-D4)

_AWS_SCRIPT = """
import json, sys
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
url = sys.argv[1]
from staffops_otel_helper import setup_telemetry, TelemetryOptions
setup_telemetry(TelemetryOptions(service_name="svc", extra_instrumentation="", metric_exporters=["none"]))
ex = InMemorySpanExporter()
trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(ex))
from staffops_otel_helper.ext.aws import instrument_aws
assert instrument_aws()
import botocore.session
from botocore.config import Config
def client(service):
    return botocore.session.get_session().create_client(
        service, region_name="us-east-1", endpoint_url=url, aws_access_key_id="AKIAEXAMPLEFAKEKEY01",
        aws_secret_access_key="fake-secret-example", config=Config(retries={"total_max_attempts": 1}))
queue = url + "/123456789012/orders"
for call in (lambda: client("sqs").send_message(QueueUrl=queue, MessageBody="m"),
             lambda: client("sns").publish(TopicArn="arn:aws:sns:us-east-1:123456789012:orders", Message="m"),
             lambda: client("s3").get_object(Bucket="b", Key="k")):
    try:
        call()
    except Exception:
        pass
print(json.dumps({s.name: dict(s.attributes) for s in ex.get_finished_spans()}))
"""


@pytest.mark.parametrize("opt_in, legacy", [
    # Go TestMessagingSystemModes.
    (None, True), ("http,database,rpc", True), ("messaging/dup", True), ("messaging,messaging/dup", True),
    ("messaging", False), ("rpc, Messaging ", False)])
def test_messaging_keys_through_botocore(aws_fake, opt_in, legacy):  # noqa: F811
    import os

    pytest.importorskip("botocore")
    pytest.importorskip("opentelemetry.instrumentation.botocore")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "AWS_"))}
    if opt_in is not None:
        env[OPT_IN] = opt_in
    out = subprocess.run([sys.executable, "-c", _AWS_SCRIPT, aws_fake], env=env, capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    spans = json.loads(out.stdout.strip().splitlines()[-1])
    for name, system, old, operation, destination in (
            ("SQS.SendMessage", "aws.sqs", "aws_sqs", "SendMessage", "orders"),
            ("SNS.Publish", "aws.sns", "aws.sns", "Publish", "arn:aws:sns:us-east-1:123456789012:orders")):
        attrs = spans[name]
        assert attrs["messaging.system.name"] == system
        assert attrs.get("messaging.system") == (old if legacy else None)
        assert attrs["messaging.operation.name"] == operation and attrs["messaging.destination.name"] == destination
        for key in ("messaging.url", "messaging.destination", "messaging.destination_kind", "aws.queue_url"):
            assert key not in attrs, key
    for name, status in (("SQS.SendMessage", 400), ("SNS.Publish", 200), ("S3.GetObject", 404)):
        assert "http.status_code" not in spans[name]
        assert spans[name]["http.response.status_code"] == status and type(spans[name]["http.response.status_code"]) is int
    assert spans["SQS.SendMessage"]["aws.sqs.queue.url"] == f"{aws_fake}/123456789012/orders"
    assert not [k for k in spans["S3.GetObject"] if k.startswith("messaging.")]


@pytest.mark.parametrize("batch", [
    {"messaging.system.name": "aws.sqs"}, {"messaging.system.name": "aws_sqs"}, {"messaging.system": "aws.sqs"},
    {"messaging.system": "aws_sqs"}, {"messaging.system": "aws_sqs", "messaging.system.name": "aws.sqs"}])
def test_messaging_inputs(batch):
    """Either key and either spelling, in the attributes and in the detection of a messaging span."""
    assert _aws_status.map_aws_attributes(batch) == {"messaging.system.name": "aws.sqs", "messaging.system": "aws_sqs"}
    assert _aws_status.map_aws_attributes(batch, legacy_messaging=False) == {"messaging.system.name": "aws.sqs"}
    start = {"rpc.system": "aws-api", "rpc.service": "SQS", "rpc.method": "SendMessage", **batch}
    assert _aws_status.aws_call_span("x", None, start, "legacy")[2]["messaging.operation.name"] == "SendMessage"


def test_messaging_other_values():
    mapped = _aws_status.map_aws_attributes
    assert mapped({"messaging.system": "aws.new"}) == {"messaging.system.name": "aws.new", "messaging.system": "aws.new"}
    assert mapped({"messaging.system.name": "aws_sns"}) == {"messaging.system.name": "aws.sns", "messaging.system": "aws.sns"}
    assert mapped({"messaging.system": 5}) == {"messaging.system": 5}
    both = {"messaging.destination.name": "current", "messaging.destination": "older", "messaging.destination_kind": "topic"}
    assert mapped(both) == {"messaging.destination.name": "current"}
    assert mapped(dict(reversed(both.items()))) == {"messaging.destination.name": "current"}


def test_an_older_aws_key_never_replaces_a_current_one_on_the_span():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    span = _aws_status._AwsTracerProvider(provider).get_tracer("t").start_span(
        "x", attributes={"messaging.destination.name": "current", "http.response.status_code": 200})
    span.set_attribute("messaging.destination", "older")
    span.set_attributes({"http.status_code": 500, "aws.queue_url": "https://q"})
    span.end()
    attrs = dict(exporter.get_finished_spans()[0].attributes)
    assert attrs == {"messaging.destination.name": "current", "http.response.status_code": 200, "aws.sqs.queue.url": "https://q"}


# ------------------------------------------------------------------------ SQLAlchemy pool (SV4, SV-D5)

POOL_NAMES = ("db.client.connections.usage", "db.client.connection.count")


def _pool_run(disabled=()):
    """The metric names of two engines, one created before setup and attached by the helper, and an app meter."""
    sqlalchemy = pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from staffops_otel_helper import metrics as helper_metrics
    from staffops_otel_helper.ext.sql import instrument_sql

    early = sqlalchemy.create_engine("sqlite://")
    reader = InMemoryMetricReader()
    original = helper_metrics.MeterProvider
    helper_metrics.MeterProvider = lambda **kw: original(**{**kw, "metric_readers": [*kw["metric_readers"], reader]})
    try:
        setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["prometheus"], prometheus_metrics_port=0,
                                         disabled_metrics=list(disabled)))
    finally:
        helper_metrics.MeterProvider = original
    assert instrument_sql(early)
    late = sqlalchemy.create_engine("sqlite://")
    for engine in (early, late):
        with engine.connect() as connection:
            connection.execute(sqlalchemy.text("SELECT 1"))
    for name in POOL_NAMES:
        metrics.get_meter("my.app").create_up_down_counter(name).add(1)
    out: dict = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                out.setdefault(sm.scope.name, {})[metric.name] = metric
    return out


def test_one_pool_metric_name_per_contrib_generation():
    """SV4: the engine the helper attaches uses the name, unit and attributes contrib uses for its own engines."""
    import inspect

    pytest.importorskip("sqlalchemy")
    engine_module = importlib.import_module("opentelemetry.instrumentation.sqlalchemy.engine")
    current = "connection_count" in inspect.signature(engine_module.EngineTracer.__init__).parameters
    # Under the helper's scope since SM14 (SV-D11), next to the duration histogram.
    pool = {n: m for n, m in _pool_run()["StaffOps.OtelHelper.Sql"].items() if n in POOL_NAMES}
    assert list(pool) == [POOL_NAMES[current]]
    metric = pool[POOL_NAMES[current]]
    assert metric.unit == ("{connection}" if current else "connections")
    state = "db.client.connection.state" if current else "state"
    assert {p.attributes[state] for p in metric.data.data_points} == {"idle", "used"}
    assert len({frozenset(p.attributes) for p in metric.data.data_points}) == 1


@pytest.mark.parametrize("pattern", [*POOL_NAMES, "db.client.connection.*", "db.client.connections.*"])
def test_disabled_pool_metric_by_either_name(pattern):
    """SV4: a pattern written for one contrib generation keeps working on the other, and only for that library."""
    got = _pool_run([pattern])
    assert not set(POOL_NAMES) & set(got.get("StaffOps.OtelHelper.Sql", {})), "dropped under the helper's scope (SM14)"
    assert "opentelemetry.instrumentation.sqlalchemy" not in got
    import fnmatch
    assert sorted(got["my.app"]) == sorted(n for n in POOL_NAMES if not fnmatch.fnmatchcase(n, pattern))


def test_pool_instrument_unknown_layout():
    from staffops_otel_helper.ext.sql import _pool_instrument

    with pytest.raises(TypeError, match="neither"):
        _pool_instrument(object, metrics.get_meter("t"))


# ----------------------------------------------------------------------------- /metrics (B34)

def test_colliding_labels_are_joined_in_key_order():
    """`a.b` sorts before `a_b`; on data points and on the resource (target_info)."""
    from staffops_otel_helper.metrics import _merged

    assert _merged({"a_b": "x", "a.b": "y"}) == {"a_b": "y;x"}
    assert _merged({"a.b": "x", "a_b": "y", "a-b": True, "c": 1}) == {"a_b": "true;x;y", "c": 1}
    plain = {"z": 1, "a": 2}
    assert _merged(plain) is plain


# --------------------------------------------------------- the logs modules of OpenTelemetry 1.46 (SM2)

def test_the_helper_imports_no_deprecated_logs_module():
    """No alias that only the helper would import is loaded (contrib 0.67b1 logging itself imports
    ``opentelemetry._logs``, so that one says nothing)."""
    script = ("import warnings, sys\n"
              "with warnings.catch_warnings(record=True) as seen:\n"
              "    warnings.simplefilter('always')\n"
              "    from staffops_otel_helper import setup_telemetry, shutdown_telemetry\n"
              "    setup_telemetry(); shutdown_telemetry()\n"
              "print([str(w.message)[:90] for w in seen if 'module is deprecated' in str(w.message)\n"
              "       and 'The opentelemetry._logs module' not in str(w.message)])\n")
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    for protocol in ("grpc", "http/protobuf"):
        env.update(OTEL_SERVICE_NAME="s", OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:9",
                   OTEL_EXPORTER_OTLP_PROTOCOL=protocol, OTEL_EXPORTER_OTLP_TIMEOUT="100")
        out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and out.stdout.strip().splitlines()[-1] == "[]", (protocol, out.stdout, out.stderr)


def test_import_logs_module():
    for name, former in _otel_logs.RENAMED.items():
        assert _otel_logs.import_logs_module(name).__name__ in (name, former)


def test_import_logs_module_reports_a_missing_dependency(monkeypatch):
    asked = []

    def missing(name):
        asked.append(name)
        raise ModuleNotFoundError("No module named 'grpc'", name="grpc")

    monkeypatch.setattr(_otel_logs.importlib, "import_module", missing)
    with pytest.raises(ModuleNotFoundError, match="grpc"):
        _otel_logs.import_logs_module("opentelemetry.exporter.otlp.proto.grpc.log_exporter")
    assert asked == ["opentelemetry.exporter.otlp.proto.grpc.log_exporter"], "the former name is not tried"


def test_every_exporter_logger_is_masked():
    """A29 on the modules the helper really uses: header values must not print through a renamed logger."""
    from staffops_otel_helper import _exporters

    for table in (_exporters._HTTP, _exporters._GRPC):
        for module_name, _ in table.values():
            module = (_otel_logs.import_logs_module if module_name in _otel_logs.RENAMED
                      else importlib.import_module)(module_name)
            for value in vars(module).values():
                if isinstance(value, logging.Logger):
                    assert value.name in _sdk_log_mask.EXPORTER_LOGGERS, module_name


@pytest.mark.parametrize("endpoint", ["http://127.0.0.1:9/secret-path", "https://127.0.0.1:9/secret-path"])
def test_grpc_endpoint_path_is_not_logged_by_the_sdk(monkeypatch, caplog, endpoint):
    """A29 ("the name only, never the path"): the gRPC exporter of SDK 1.46 logs the path it finds in the variable."""
    from staffops_otel_helper._exporters import build_otlp_exporter

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    options = TelemetryOptions(service_name="s")
    options.resolve_from_env()
    for signal in ("traces", "metrics", "logs"):
        build_otlp_exporter(options.otlp_export(signal)).shutdown()
    assert "endpoint path is ignored by the gRPC exporter" in caplog.text and "secret-path" not in caplog.text


def test_schema_url_survives_a_merge_with_the_current_schema():
    """SV1: an application that merges a v1.45 resource keeps the attributes and the URL."""
    from staffops_otel_helper.setup import SCHEMA_URL

    merged = Resource({"a": 1}, SCHEMA_URL).merge(Resource({"b": 2}, "https://opentelemetry.io/schemas/1.45.0"))
    assert dict(merged.attributes) == {"a": 1, "b": 2} and merged.schema_url == SCHEMA_URL


