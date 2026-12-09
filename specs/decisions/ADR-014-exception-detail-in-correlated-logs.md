# ADR-014: Exception detail goes to a correlated log; spans carry only the exception type

**Status**: Accepted | **Date**: 2026-11-11 | **Deciders**: repo owner (decision during the .NET C14a review)

## Context

When an instrumented call fails, OpenTelemetry instrumentations record an
`exception` span event with `exception.type`, `exception.message` and
`exception.stacktrace`. For database calls the message is the server's error
text, and that text can carry literal values from the statement or from the
data. Measured on the .NET C14a probe (Npgsql 10, MySqlConnector 2.6):

- `Duplicate entry 'mydupsecret' for key 'c14a_dup.PRIMARY'`
- `22P02: invalid input syntax for type integer: "pgcastsecret"` (repeated
  under `MessageText:` in the stack trace)

The helpers already strip the span status description on failed DB spans and
sanitize the query text (contract A25), but the event kept the same text. A25
recorded that as an accepted residual in every language.

The owner ruled: traces are for identifying and counting failures (span
status, `error.type`, span metrics); the detail of an exception belongs in a
log, linked to the trace by trace/log correlation (same `trace_id` and
`span_id`). If other exceptions raise the same problem, the same path applies.

## Decision

1. **On the span:** a failed call keeps status ERROR (without description),
   `error.type`, and the domain status attributes (e.g.
   `db.response.status_code`). The `exception` event, if kept, carries only
   `exception.type`: no `exception.message`, no `exception.stacktrace`.
2. **In the logs:** the helper emits one log record for the exception, in the
   span's context so that it carries the span's `trace_id` and `span_id`. The
   record has severity ERROR, the exception message as the body, and the
   attributes `exception.type`, `exception.message` and
   `exception.stacktrace`. It goes through the language's normal log pipeline
   (OTLP when a logs exporter is active, else the stdout fallback, D6) and is
   subject to the helper's log-level rules.
3. **Scope now:** DB client spans in all four languages: Go `ext/otelsql`,
   Python `[sql]`, Node.js `-sql`, .NET `StaffOps.OtelHelper.Sql` and the core
   DB span rules. Contract A25 is amended accordingly; .NET implements it in
   C14a, and Go, Python and Node.js in a contract task scheduled before
   their next release candidate.
4. **Rule for everything else:** any other instrumentation whose exception
   text can carry data (request or message payloads, user input, values)
   follows the same pattern when it is changed or reviewed: type on the span,
   detail in a correlated log. Existing HTTP/gRPC/messaging exception events
   are reviewed against this rule as a separate task; this ADR does not change
   them by itself.

## Rationale

1. Traces are sampled, retained and indexed for analysis (Tempo, span
   metrics); they should identify and count failures, not store payload-like
   text. The type plus the status code is enough to group and alert.
2. Logs are the signal built to carry free text, and the place where
   retention, access control and redaction for application text are already
   handled.
3. Correlation keeps the debugging path: from a failed span, the log with the
   same `trace_id`/`span_id` gives the full message and stack trace.
4. One rule in every language keeps parity (the contract's core principle) and
   avoids a per-instrumentation judgement call.

## Consequences

### Positive
- No literal values or row data in span events of failed DB calls.
- Failures stay countable from traces (`error.type`, status, span metrics) and
  fully explained in logs, linked by trace id.
- A single, documented rule for future instrumentations.

### Negative
- Viewing a span alone no longer shows the error message; the reader must
  follow the trace-to-logs link (Grafana Tempo → Loki).
- The exception text now lands in the log backend: logs must be treated as
  possibly containing data values (retention, access control). This is the
  owner's intended trade-off, not a sanitization of the text.
- With no logs exporter and no stdout fallback reader, the detail is only on
  stdout; with logs disabled (`OTEL_LOGS_EXPORTER=none` with no fallback, or
  an app log level above ERROR), the detail is not kept anywhere.
- Some SDKs offer no API to remove an event from a finished span (.NET
  `Activity`); the implementation may need driver options, exporter-side
  rewriting or a Collector rule, decided per language.
- *Added 2026-11-11 (.NET C14a round 3, exception to decision 1):* .NET
  MySqlConnector 2.6 adds its `exception` event after the span has stopped,
  so only the helper's own trace exporters can rewrite it in time. A trace
  exporter or processor the application adds itself still receives the full
  `exception.message` and `exception.stacktrace` for MySqlConnector, and no
  correlated record is written on that path. Recommended: export through the
  helper (`AddOtelHelper` exporters), or delete the two attributes at the
  Collector (`transform` processor, `spanevent` context, on spans with
  `db.system` or `db.system.name`; snippet in `dotnet/HOW-TO.md` §14, not
  tested).

- *Added 2026-11-11 (.NET C14c, decision 4 applied):* AWS SDK client spans
  are in scope for .NET. Measured: the AWS SDK for .NET copies the service's
  error message verbatim, and DynamoDB (DynamoDB Local 2.6.1) quotes request
  literals in it (`Invalid UpdateExpression: Syntax error; token: "98765",
  near: "= 98765"`). The records use the category `StaffOps.OtelHelper.Aws`.
  Go records no AWS exception event; Python and Node.js still keep the AWS
  message in theirs (contract A27 residual) until their AWS packages are
  reviewed against this rule — tracked in contract task A36, whose scope was
  extended to AWS SDK clients on the same date.

- *Deviation, added 2026-11-19 (contract task A36 review, coordinator
  decision D-a; the owner may revisit):* semantic conventions v1.45, as cited
  by the A36 review, suggest severity WARN for an exception recorded on a
  database CLIENT span and the event name `db.client.operation.exception`.
  The helper keeps severity ERROR and the `exception` naming in every
  language, on purpose: parity with .NET C14a and with the D15 failure
  records (one channel, one query and one alert rule for failures). Revisit
  when the database exception conventions are stable.

- *Added 2026-11-19 (contract task A37, decision 4 applied to HTTP and gRPC;
  owner decisions of the same date):* the helper's HTTP, gRPC and framework
  spans are in scope in Go, Python and Node.js, the span status description
  included. Server and framework spans keep a type-only `exception` event
  and write one correlated ERROR record per span, sampled or not; client
  spans keep a type-only event and write no record (the failure is the
  server's to explain, and one record per client call would double the
  records of every failed request); Go drops the otelgrpc description and
  writes no record. Python `uvicorn.error` and .NET Kestrel keep their own
  framework records (documented only). .NET is parked (dotnet tasks C20,
  C21). Mechanics: contract design D15, amendment of 2026-11-19.
  *Note 2026-11-30 (owner):* C20 and C21 un-parked and implemented
  (`specs/dotnet-otel-helper/design.md` D-NET18), pending review; .NET
  writes no helper record for a gRPC server failure because Grpc.AspNetCore
  catches the handler's exception (its own correlated log stands in; owner
  question open there). *Note 2026-11-30, later the same day:* C21 ruled
  (a) by the owner — keep it documented (contract D15 amendment table row
  ".NET gRPC SERVER"); C20/C21 refuted (`observability` + `dev`, three
  rounds) and code-reviewed; the .NET rc and re-soak remain.

- *Added 2026-12-08 (contract tasks A52, A53; owner ruling
  [ADR-018](ADR-018-0.3.0-scope-expansion.md) R13):* decision 4 applied to
  Redis in Go, Python and Node.js, and to AWS in Python and Node.js. Go
  `ext/otelaws` has no exception event. A cluster call writes one record if
  and only if the application's call fails. Mechanics and known limits:
  contract design D16, amendment of 2026-12-08.

### Neutral
- Applications that need the old behavior can record their own events; the
  helper documents how.

## When this decision would be wrong

- A backend or workflow that cannot correlate traces and logs (no shared
  trace id) is in use, so the detail becomes unreachable from a failed span.
- Exception messages of a given instrumentation are proven to never carry
  data (e.g. fixed error codes only); then keeping the message on the span is
  harmless and this ADR's cost has no benefit for that case.
