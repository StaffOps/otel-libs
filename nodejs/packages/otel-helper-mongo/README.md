# @staffops/otel-helper-mongo

MongoDB instrumentation for [`@staffops/otel-helper`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md):
the official `mongodb` driver, **7.0 to 7.10**, through the package's own
`InstrumentationBase` (contrib `@opentelemetry/instrumentation-mongodb` is not
used: it makes one span per command).

> **Not released yet (`0.3.0-rc.2`)**: the package is in the tree at the
> version of the other six and is first published with the next Node.js
> release; until then install it from `npm pack` tarballs
> ([Installation](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#from-npm-pack-tarballs-an-unreleased-commit)).
> Install an exact version, the same as the core's (the peer dependency pins it).

```js
const { setup } = require('@staffops/otel-helper');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');

setup({ instrumentations: [mongoInstrumentation()] }); // or mongoInstrumentation({ metricTarget: false })
const { MongoClient } = require('mongodb'); // after setup(); connect clients after it
```

- Scope: spans, the duration metric and the failure records are under
  `StaffOps.OtelHelper.Mongo` with this package's version, the name Go and
  Python use.
- **One CLIENT span per API call**: server selection, pool checkout and every
  retry are inside it. A bulk write split into several server batches
  (`insertMany`, `bulkWrite`, `MongoClient.bulkWrite`) is one span; a retried
  `commitTransaction` is one span. A cursor batch the caller asks for
  (`next()`, `toArray()` past the first batch, a change stream) is its own
  `getMore` span, a sibling of the cursor-creating span, with
  `db.mongodb.cursor_id` on both and a link to the creating span. An
  iteration served from the buffered batch sends nothing and has no span.
  `killCursors` and `endSessions` have no span. An idle change stream makes
  about one `getMore` span per await period (`maxAwaitTimeMS`).
- Keys (semantic conventions v1.45): `db.system.name=mongodb` (and, until 1.0,
  the legacy `db.system`, by `OTEL_SEMCONV_STABILITY_OPT_IN`), `db.namespace`,
  `db.collection.name` (collection commands only), `db.operation.name` = the
  command the call sends (`findOne` → `find`, `insertMany` → `insert`,
  `countDocuments` → `aggregate`, `estimatedDocumentCount` → `count`, a
  `bulkWrite` of one request type → `insert`/`update`/`delete`, mixed →
  `bulkWrite`, `runCommand` → the command's first key), `db.operation.batch.size`
  (a collection or client `bulkWrite` of two or more requests; never
  `insertMany`), `server.address` = the client's **configured** address (the
  seed list, sorted, at most five, or `mongodb+srv://<host>`; `server.port`
  only for one endpoint on another port than 27017) and `network.peer.*` = the
  server of the last attempt as the driver's topology names it (the host and
  port of its server description, for example the replica-set member
  `m1.example.com` / `27018`), never the socket's IP; the attempt events carry
  the same form. A client `bulkWrite` is `bulkWrite admin`
  (namespace `admin`, no collection). Span name:
  `{operation} {collection}`, else `{operation} {namespace}`.
- **No query text**: neither `db.query.text` nor `db.statement`, no option for
  it in 0.3.0.
- **A failed call** ends ERROR without a description, with
  `db.response.status_code` and `error.type` = the server code (`11000`; for a
  bulk error the write error with the lowest request index, then the
  write-concern error), else the error's type name (`MongoNetworkError`,
  `MongoOperationTimeoutError`; a network error inside a bulk reads
  `MongoNetworkError`, not `MongoBulkWriteError`). The `exception` event has
  the type only; the server's message and the stack go to one ERROR record in
  the span's context (logger and scope `StaffOps.OtelHelper.Mongo`), sampled or
  not. A duplicate-key message quotes the key value: treat the log pipeline as
  sensitive. A sensitive command (`createUser`, `saslStart`, …) records no
  text. Never recorded: documents, `errInfo`, `keyValue`, credentials.
- **Not failures**: the caller's cancellation (`AbortError` from your
  `signal`), an `abortTransaction` error the driver swallows, and any abort run
  by `withTransaction`. A timeout is a failure: `maxTimeMS` (server code 50), `socketTimeoutMS`
  (`MongoNetworkTimeoutError`), and `timeoutMS` on drivers 7.0 to 7.7
  (`MongoOperationTimeoutError`; from 7.8 the driver ignores `timeoutMS`). A
  failed attempt that a retry recovers adds one span event
  `otelhelper.db.attempt_failed` (`error.type`, `db.response.status_code`, the
  attempt's `network.peer.*`; no message).
- `db.client.operation.duration` (histogram, seconds) once per call, equal to
  the span's duration, sampled or not, with the span's database keys, the
  configured address and the failure keys; never `network.peer.*` or cursor
  ids. `metricTarget: false` drops `db.namespace` and `db.collection.name` from
  the metric (spans keep them). No exemplars in Node.js.

Caveats:

- **The driver must be in the tested range** (7.0 to 7.10). The package patches
  internal driver functions (`executeOperation`, the bulk executors, the
  session's commit and abort); for another version it writes one diagnostics
  line and patches nothing, and your app is not affected.
- **Command monitoring stays as you set it**: `network.peer.*`, the attempt
  events and the cursor ids come from the patched `Connection.prototype.command`,
  not from `monitorCommands` (which would make the driver deserialize every
  reply a second time). Clients connected before `setup()` are covered too.
- **Auto-encryption**: the driver's own internal clients (key vault,
  `mongocryptd`) run their operations through the same patched paths, so they
  get spans of their own (one per call they make), and an encrypted command is
  recorded once, after encryption.
- **Auto-connect before a bulk**: on a client that is not connected yet,
  `Collection.bulkWrite` and `insertMany` connect before the bulk point, so the
  connect time is outside that span, and a failed connect raises without a
  span. Other calls connect inside their span.
- **Load order**: call `mongoInstrumentation()` (or `setup()`) before your app
  requires `mongodb`. A driver required earlier is still patched on the first
  enable only when no other instrumentation (another opt-in factory, an earlier
  `setup()`) existed when it was loaded; otherwise it stays unpatched, with no
  diagnostics line (the shared require hook caches the file it saw; the same
  holds for `-sql` and `-redis`).
- **Bundled apps**: a bundler that inlines the driver (no `node_modules/mongodb`
  at run time) bypasses the patches. ES module apps that import the driver are
  covered (it is CommonJS).
- GridFS (`GridFSBucket`) has no span of its own: each collection call it makes
  (`insertOne`, `find`, `deleteMany`, `createIndex`, …) is one span.
- Transactions: the spans of the operations inside a transaction are children
  of your span (as Python); `commitTransaction` / `abortTransaction` are spans
  of their own (namespace `admin`) when a command is sent.
- A record of an unsampled call, or of a trace the gateway's tail sampler
  drops, points at a trace the backend does not keep: Loki → Tempo does not
  resolve for it.

Exports (the 0.x API contract, [API stability](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#api-stability-0x)):
`mongoInstrumentation(options?)`, `VERSION`; types `MongoInstrumentationOptions`, `MongoInstrumentation`.

Details: [HOW-TO §9 MongoDB](https://github.com/StaffOps/otel-libs/blob/main/nodejs/HOW-TO.md#mongodb-staffopsotel-helper-mongo).
Peer dependencies: `@staffops/otel-helper` (same version), `@opentelemetry/api`
`>=1.10.0 <1.11.0`. Node.js 22.15.0 or newer. License: Apache-2.0.
