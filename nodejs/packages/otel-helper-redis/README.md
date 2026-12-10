# @staffops/otel-helper-redis

Redis instrumentation for [`@staffops/otel-helper`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md):
node-redis (`redis`, `@redis/client`) and `ioredis`, through the official
`@opentelemetry/instrumentation-redis` and `-ioredis`.

> **Release candidate `0.3.0-rc.2`**, published to npmjs (dist-tag `next`, with
> provenance) and to GitHub Packages. Install an exact version, the same as
> the core's (the peer dependency pins it):
> `npm install @staffops/otel-helper@0.3.0-rc.2 @staffops/otel-helper-redis@0.3.0-rc.2`.
> Never a bare `npm install @staffops/otel-helper-redis`: until the first
> stable release, `latest` is a deprecated `0.0.0-bootstrap.0` placeholder.

```js
const { setup } = require('@staffops/otel-helper');
const { redisInstrumentation } = require('@staffops/otel-helper-redis');

setup({ instrumentations: [redisInstrumentation()] }); // or redisInstrumentation({ ioredis: true, redis: false })
const { createClient } = require('redis'); // after setup()
```

- Scope (task SM14): node-redis and ioredis spans are under
  `StaffOps.OtelHelper.Redis` with this package's version (before:
  `@opentelemetry/instrumentation-redis`, `-ioredis`), the name Go and Python use.
- Spans are named by the command, uppercased (`SET`; connection spans
  `connect`), with `db.system.name=redis` (and, until 1.0, the legacy
  `db.system`, and the legacy `db.statement` = `db.query.text` in the same
  mode), `db.operation.name`, `server.address`/`server.port` and
  `db.query.text` as `SET ? ?`: no keys, values or passwords.
  `db.operation.name` is the command as the client provides it (node-redis
  `SET`, ioredis `set`; not normalized, as semconv recommends).
- One span per command, an ioredis command issued before `ready` included
  (its span covers the wait for the connection), and a command ioredis retries.
  node-redis has one `connect` span per `client.connect()`. ioredis's own
  connection spans (`connect`, `HELLO`, `CLIENT`, `INFO`) are exported only
  when the client's next command fails, or at once for a failure with a record
  (specs/semconv-v1.45 SV12, ruling Q16; at most 16 held per client; HOW-TO).
- A failed command keeps status ERROR without a description; `error.type`
  is the Redis reply code (`WRONGTYPE`, `ERR`), else `_OTHER`. The exception
  event has the type only; the server's text, without the arguments it quotes,
  and the stack go to one ERROR log record in the span's context.
- No Redis metrics. ioredis traces every connect and reconnect handshake as
  root spans; an ES module app needs the loader hooks for ioredis
  (`node --import @staffops/otel-helper/register`).
- One `redisInstrumentation()` per process and per `setup()`; create it
  before loading the clients, which stay your app's dependencies (before or
  after requiring `@staffops/otel-helper`: its first call builds the core
  instrumentations first, task A41).

Exports (the 0.x API contract, [API stability](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#api-stability-0x)):
`redisInstrumentation(options?)`, `VERSION`; types `RedisInstrumentationOptions`, `RedisInstrumentation`.

Details, caveats and a Collector filter for the ioredis handshake roots:
[HOW-TO §9](https://github.com/StaffOps/otel-libs/blob/main/nodejs/HOW-TO.md#redis-staffopsotel-helper-redis). Peer
dependencies: `@staffops/otel-helper` (same version), `@opentelemetry/api`
`>=1.10.0 <1.11.0`. Node.js 22.15.0 or newer. License: Apache-2.0.
