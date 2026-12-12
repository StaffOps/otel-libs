# Soak summary — Phase K on `k8s01`, 2026-11-23 … 2026-11-26 (task K11)

Evidence for `0.3.0` final: config-contract
[D10 — Release](../../config-contract-v0.3/design.md#d10--release) links this
page. Spec: [requirements](../requirements.md) ("Acceptance in Phase K terms
(r6.2)"), [design](../design.md) (K-D10…K-D22), [tasks](../tasks.md) (r6.2).
Assembled 2026-11-26, updated 2026-11-27 (owner rulings and K11 review
round 1); round 2 of the refutation and `code-review` pending.

> **2026-12-03 — superseded as the D10 evidence** by the combined
> four-language re-soak below (owner ruling 2026-11-30, later). Everything
> after that section is the history of the first soak (2026-11-23 …
> 2026-11-27) and stays unchanged.

## Combined re-soak, 2026-12-02 … 2026-12-04 (D10 evidence for `0.3.0` final)

Scope (2026-12-04, K11 observability review): SR4 and the K8a verdicts hold
for `soak/combined-20261202` (`4d8004b`). Any change under `go/`, `python/`,
`nodejs/packages/` or `dotnet/` after it — the MongoDB, Kafka and RabbitMQ
packages the owner moved into `0.3.0` on 2026-12-04 included (recorded with
their spec change) — re-opens them unless the owner's final-validation
decision covers it. Node.js SR4 is held by ruling (footnote 5), not measured.

One tag for every run: `soak/combined-20261202` on `4d8004b` (on origin);
demo images `ef67962` in all twelve Deployments (`state.json` `tag`, equal
to `demo-tag.sh` at the tag and at HEAD); digests recorded in each run's
`state.json` at its start (`soak.py`, K11 fix of the first soak), listed in
each per-run report. Order as ruled: K-cal → K8b + K8b-x → K-shut + K3 + K5
→ K8a 2 h, then K8a 12 h (owner ruling 2026-12-03, later). All four
languages judged, Go for the first time (DE16 closed AG17).

| Run | Task | Window (UTC) | Run-start commit (`state.json`, freeze paths clean) | Report |
|---|---|---|---|---|
| `kcal-20261202b` | K-cal | 2026-12-02T15:27:19Z … 17:33:30Z | `c13c21c` | [kcal-20261202b.md](kcal-20261202b.md) |
| `k8b-20261202b` | K8b + K8b-x | 2026-12-02T17:58:43Z … 20:01:50Z | `c13c21c` | [k8b-20261202b.md](k8b-20261202b.md) |
| `kshut-20261202` | K-shut + K3 + K5 | 2026-12-02T21:34:39Z … 21:47:46Z | `c13c21c` | [kshut-20261202.md](kshut-20261202.md) |
| `k8a-20261202` | K8a passive, 2 h = 30 min warm-up + 90 min judged | 2026-12-02T23:26:10Z … 2026-12-03T01:26:13Z | `0b71219` | [k8a-20261202.md](k8a-20261202.md) |
| `k8a-20261204c` | K8a passive, 12 h = 90 min warm-up + 10 h 30 min judged, loop on the VPS ⁵ | 2026-12-04T06:07:28Z … 18:07:40Z | `a3f8120` | [k8a-20261204c.md](k8a-20261204c.md) |

Each report's "Commit" is the tag's commit (`4d8004b`); a report notes when
`state.json` records a later run-start commit. The commits between the tag
and each run start (`c13c21c`, `0b71219`) change soak tooling, its tests and
fixture, specs, docs and the allowlist only — see "Code freeze" below.
Between the tag and `a3f8120` (K8a 12 h) also `a208586` (docs), `bbb4bb7`
(K11 review fixes to the soak tooling) and `a3f8120` (a deferred task row);
`git diff --stat 4d8004b a3f8120 -- go python nodejs dotnet demo
testing/k8s/build-demo.sh` is empty.

> **K8a 12 h verdict** (owner rulings 2026-12-03, later, and 2026-12-04;
> design S-D5 notes): run `k8a-20261204c` replaces the 2 h K8a rows for SR4
> and D10; those rows and footnote 3 stay as history. Attempts that are not
> verdicts: `k8a-20261203` (laptop; guard reads stop at 10:58:17Z, trap at
> 15:15:30Z, no window record); `k8a-20261203b` (laptop; one blind guard
> read at 19:09:09Z, window invalid); `k8a-20261204` (laptop, stopped 05:21Z
> when the owner moved the loop to the VPS); `k8a-20261204b` (VPS, failed
> before its window: the temporary ServiceAccount could not list nodes for
> `demo/preflight.py`; granted, re-run as `k8a-20261204c`).

### Verdicts per language and check (combined)

| Check (run) | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| K-cal fixed-family k, 3 services (`kcal-20261202b`; attempt `kcal-20261202` refused by the `GO_FIX_MARKERS` defect, fixed in `c13c21c`) | PASS (qualified, first time) | PASS | PASS | PASS |
| K-cal drain / loaded rate | drain 3.08–3.14 msg/s; steps 2 / 5 / 10 / 20 req/s clean → loaded rate 10; rate cap FAIL at 10 as designed (7 msg/s enqueued) → K8b at 4 req/s = floor(drain / 0.7); drain wait ended undrained (990 s against 900 s planned, ≈ 1 125 left) | same | same | same |
| K8b copy fixed families, 3 services (`k8b-20261202b`; attempt `k8b-20261202` refused by the entry gate) | PASS (exact) | PASS (exact) | PASS (exact) | PASS (exact) |
| K8b gateway families and drain | PASS (exact) | PASS (exact) | PASS (exact) | PASS (exact) |
| K8b-x api → backend failed share | PASS | PASS | PASS | PASS |
| K8b-x secret canary (37 sources; 16 of them empty) ⁴ | PASS | PASS | PASS | PASS |
| K8b-x SR9 orphans (260 traces, 0 orphans, 0 missing) | UNQUALIFIED ¹ | UNQUALIFIED ¹ | UNQUALIFIED ¹ | UNQUALIFIED ¹ |
| K8b-x SR10 parity (one verdict, four languages) | FAIL ² | FAIL ² | FAIL ² | FAIL ² |
| K8b-x per-severity log counts (AG6) | REPORT-ONLY | REPORT-ONLY | REPORT-ONLY | REPORT-ONLY |
| K-shut old-process count (`kshut-20261202`) | PASS 3 212 in [2 884, 3 495] | PASS 3 212 in [2 880, 3 500] | PASS 3 212 in [2 880, 3 500] | PASS 3 220 in [2 884, 3 500] |
| K-shut exit within grace (15 s), code 0 | PASS 0.02 s | PASS 0.88 s | PASS 0.69 s | PASS 0.59 s |
| K3 identity, nonce roll, 3 services | PASS | PASS | PASS | PASS |
| K3 identity, shut roll (api) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) |
| K5 labels, 3 services | PASS | PASS | PASS | PASS |
| K8a 12 h threads, FDs, goroutines / thread pool, restarts, 3 containers (`k8a-20261204c`) | PASS | PASS | PASS (runtime n/a, AG12) | PASS |
| K8a 12 h RSS / working set slope | PASS (measured) | PASS (measured) | node-worker REPORT-ONLY (FAIL) by ruling ⁵; api, backend PASS (measured) | PASS (measured) |
| SR10 parity over the K8a 12 h judged window | FAIL ² | FAIL ² | FAIL ² | FAIL ² |
| `verify.py demo` after K8a 12 h (15 min, settled) | PASS (XFAIL 1) | PASS | PASS | PASS |
| *History:* K8a 2 h threads, FDs, goroutines / thread pool, restarts, 3 containers (`k8a-20261202`) | PASS | PASS | PASS (runtime n/a, AG12) | PASS |
| *History:* K8a 2 h RSS / working set slope | REPORT-ONLY ³ (3 of 3 above 1 %/h) | REPORT-ONLY ³ (backend above; api, worker PASS) | REPORT-ONLY ³ (3 of 3 above) | REPORT-ONLY ³ (3 of 3 above; watch list) |
| SR10 A56 / A58 items over the K8a judged window | closed (no item) | closed | closed | closed |
| *History:* `verify.py demo` after K8a 2 h (15 min, settled) | PASS (XFAIL `b.db_client`, A43) | PASS | PASS | PASS |
| K10 / K10b failure modes | not run (AG13) | not run (AG13) | not run (AG13) | not run (AG13) |

1. The class-none cells (error scenarios without a trace id in the k6
   reservoir) found 2–7 traces by Tempo search for N = 10; the 260 fetched
   traces had no orphan. SR9 has never qualified in this soak (same pattern
   in `k8b-20261125`): structural until k6 records the trace id of error
   responses or the class-none search widens.
2. 323 items: 254 documented, 62 FAIL, 7 UNMEASURED. After the owner
   rulings of 2026-12-02 (Python schema DDL span `accepted` as demo code
   DE-D7; the 9 `k8b-20261125` run-scoped `unmeasured` entries removed;
   traffic rule fixed for gauges), the offline re-judge gives **255
   documented, 7 UNMEASURED, 61 FAIL**: 34 items on `needs-row` entries and
   27 on `proposed` entries wait for their gaps rows (A50 docs pass); 34
   FAIL with `--sr10-accept-proposed`. AG14 (A54), AG15 (A55), AG18 (A57)
   and the Python ASGI pair (A59) closed in this run; no regression
   (`observability` classification). The K8a judged-window read
   (`--only parity`): 321 items, 256 documented, 65 FAIL, 0 UNMEASURED,
   neither the A56 item nor the A58 items — AG16 and AG19 closed. The 4
   FAIL more than the re-judge are worker
   `http_client_request_duration_seconds_{count,sum}` label keys that had no
   traffic in K8b: `network_protocol_name` (Go only) and `url_scheme`
   (missing in Python) — measured gaps without an allowlist entry, for A50
   (Python's `url.scheme` needs its semconv requirement level checked first).
   The K8b re-judge keeps its 7 UNMEASURED as read at `c13c21c` (before the
   gauge rule); one of them (`db_client_connection_count`
   `db_client_connection_pool_name`) is documented under the fixed rule in
   the K8a read. The K8a 12 h judged-window read (`k8a-20261204c`): 320
   items, 256 documented, 64 FAIL, 0 UNMEASURED; the 64 are the 2 h read's
   65 less `api span CLIENT` — no new item and identical have/missing sets.
   Both reads ran on the same images, so this shows the read is stable over
   12 h, not the absence of a regression; the regression baseline is the K8b
   classification above. `api span CLIENT` is absent; unverified hypothesis:
   go-redis `CLIENT SETINFO` runs only on connection open, all opened in the
   warm-up. It stays for A50.
4. 16 of the 37 sources scanned 0 lines: the 12 demo container logs (the
   apps write nothing to stdout or stderr under OTLP) and 4 Collector /
   agent logs. The PASS covers the no-failure path; the SDK error-text path
   under export failure is K10, not run (AG13).
3. Owner ruling 2026-12-03 (design S-D5 note): in the 2 h window the memory
   rows are report-only. Control: the same rule over the first 2 h of
   `k8a-20261124b` FAILs 9 of 12 containers although that run passed all of
   them over its 10 h 30 min judged span. The SR4 leak claim then rested on
   `k8a-20261124b` (superseded 2026-12-03, later: it rests on `k8a-20261204c`); .NET (rc.5, A60) is on the watch list.
5. Owner ruling 2026-12-04, re-decided on corrected figures (design S-D5
   note): node-worker RSS and working set FAIL the full-span slope
   (626 623 and 638 655 B/h, 1.07 and 1.02 × the 1 %/h limit; last/first
   15 min median ratio 1.14 and 1.13) with a second half
   (12:52:28Z..18:07:28Z) of 0.14 %/h; the hourly RSS rises in steps
   (+1.8, +2.1, +1.1 MB, then +0.5 MB at 18:07Z), 58.5–58.8 MB from 12:37Z to 17:37Z, then 59.3 MB at 18:07Z, the
   end of the judged span. The two rows read REPORT-ONLY (FAIL) by ruling
   (`--report-only rss,working_set`, recorded in `soak-passive.json`). The
   flag is per rule, not per container: RSS and working set of all 12
   containers are outside the container verdicts; the other 11 measured
   PASS. The loop ran on the VPS (`k8s-vps`, Tailscale route to k8s01) as
   a temporary ServiceAccount `dev-otel-libs:otel-libs-soak` (view,
   `services/proxy` in three namespaces, `edit` and namespace patch in
   `dev-otel-libs`, nodes get / list), a deviation from K-D15's laptop by
   owner decision 2026-12-04, deleted by the argocd session once the K11
   evidence is committed (date in `tasks.md`). The verdict reads, the report and its secret scan ran there;
   the report file arrived with sha256
   `84e333ac44289fba89dc4e72ea2bdac07be935a0221c029fd5de8252aa9c440f` and
   matched. *(Corrected 2026-12-04, K11 re-review: the ruling string in
   `soak-passive.json` and the report says "rises in shrinking steps"; the
   steps are +1.8, +2.1, +1.1 and +0.5 MB, not shrinking. Its reversal
   means a window of at least 12 h, as in the design note. The report now
   carries a hand-added corrigendum line saying so; its sha256 is
   `98dfe2bbb6b1a423e684220f630df631117e2d93b1c57bd68d0ff4b5421f43f3`.)*

### Watch list (combined)

| Container | Signal | `k8a-20261204c` (12 h) | Earlier |
|---|---|---|---|
| node-worker | RSS full-span / second-half slope; last/first 15 min ratio | 626 623 / 83 957 B/h (1.07 × limit, REPORT-ONLY by ruling); ratio 1.14 (above 1.10); 59.3 MB (10^6 B, cAdvisor `container_memory_rss`) at the span's end | on the `k8a-20261124b` list: 0.89 × limit, settled at 58.4 MB after about 7 h (images `7080d19`) |
| node-api | RSS full-span / second-half slope | 286 676 / 137 823 B/h (0.59 × limit); ratio 1.07 | — (added: the highest full-span PASS slope) |
| go-backend | RSS / working set second-half slope | 145 714 / 184 736 B/h (0.79 / 0.95 × limit; full span 0.04 / 0.23); end/start ratio 1.00 / 1.02 | — (added; above the 0.9 trigger of the 2026-11-25 reversal, an open owner decision; a dip-and-recover with no net growth over 10 h 30 min, consistent with the Go GC. Next window: a leak if the second-half working-set slope > 1.0 × limit or the ratio > 1.05) |
| Node.js (all three) | full-span ratio last/first 15 min | 1.05, 1.07, 1.14 (api, backend, worker), the highest of the four languages; node-backend's second half negative | — (library-wide slow settle or growth; only V8 heap metrics can tell them apart, AG12) |

Reversal (S-D5 note 2026-12-04): the next K8a window of at least 12 h (90 min
warm-up + 10 h 30 min judged) before the next release
judges a leak if node-worker's last-15-min RSS median exceeds 59.3 MB or its
second-half RSS slope exceeds 0.5 × its limit → investigate before that
release.

Closed: the .NET item of 2026-12-03. Over the 12 h judged span every .NET
container PASSes both memory rules (full-span RSS slopes −281 486,
−165 376 and +138 919 B/h for api, backend, worker, against limits of
567 992, 561 398 and 503 603 B/h; dotnet-worker's second half falls
586 681 B/h); the 2 h rises did not recur over the 12 h judged span
(consistent with warm-up, which is not judged). Also closed, from the
`k8a-20261124b` list: dotnet-api thread pool 4↔5 (12 h slope −0.012 /h
against 0.19, ratio 1.25 report-only), python-backend threads (slope 0) and
dotnet-worker (RSS above).

### Guards and windows (combined)

K8a 12 h (`k8a-20261204c`): window valid, 721 window reads (724 guard
records), 0 non-ok, 0 blind, 0 transport retries, no finding, trap clean
(secret patterns 0, canary lines 0, as reported by the VPS operator from
`trap.jsonl`); its end-of-window `verify.py demo` (18:30:10–18:38:55Z,
after the restore's grace) PASS 58, XFAIL 1, NA 5. Evidence (gitignored;
on the VPS, copy pending as of 2026-12-04):
`runs/k8a-20261204c/{windows,guard,trap}.jsonl`, `soak-passive.json`,
`soak-extras-parity.json`, `verify-demo-end.txt`,
`node-worker-memory-hourly.{json,txt}`.

Every 2 h-campaign run's windows valid and its trap clean: K8a 121 window reads, 123
guard reads, 0 non-ok, 0 transport retries; K8b 127 guard reads, 0 non-ok;
K-shut 17, 0 breach, 3 findings in 2 reads (the ztunnel shut exemption: 2 refused k6 lines to a deleted api pod, cap 20; `soak-k6-shut` → go / node / python api other edges +1); K-cal 189, 0 non-ok, 1 transport retry. The
end-of-K8a `verify.py demo` was BLOCKED twice by its pre-flight (the trap's
restore restarted the pods at 2026-12-03T01:26:20–26Z and the 15 min window
began before that); the read at 01:45:30Z is the verdict: PASS 58, XFAIL 1 (Go `b.db_client`, A43), NA 5 (`runs/k8a-20261202/verify-demo-end.txt`). The
start-of-window `verify.py demo` was not recorded (as AG20).

### Code freeze (combined)

`git diff soak/combined-20261202..HEAD` over `go python nodejs dotnet demo
testing/k8s/build-demo.sh` (with and without the `*.md` exclusion) is
**empty**; `demo-tag.sh` prints `ef67962` at the tag and at HEAD. Under
`testing/k8s/demo` (a `FREEZE_PATHS` entry, not an image input) only the
soak tests, the parity fixture and its recorder changed (`0b71219`). Each
run started with `FREEZE_PATHS` clean (`state.json` `dirty: false`).

### Owner rulings in the combined re-soak

- 2026-12-02: SR10 — the Python schema DDL span is an `accepted` DE-D7
  entry; the 9 `k8b-20261125` run-scoped `unmeasured` entries are removed;
  the traffic rule is fixed for gauges.
- 2026-12-03: K8a memory rows report-only in the 2 h window; .NET on the
  watch list.
- 2026-12-03, later: K8a re-run at 12 h = 90 min + 10 h 30 min on
  `ef67962`; its verdict replaces the 2 h window's.
- 2026-12-04: the K8a loop moves to the VPS with a temporary, scoped
  ServiceAccount (footnote 5); node-worker memory rows report-only for
  `k8a-20261204c`, re-decided on corrected figures (1.07 / 1.02 × limit,
  59.3 MB at the span's end), with the 59.3 MB / 0.5 × limit reversal over
  a window of at least 12 h; node-worker stays on the watch list.


Per-run reports (written by `verify.py soak report`, secret scan inside):

| Run | Task | Window (UTC) | Soaked commit (tag) | Report |
|---|---|---|---|---|
| `k8a-20261124b` | K8a passive | 2026-11-24T15:16:59Z … 2026-11-25T03:16:59Z (12 h) | `1404f9c` (`soak/k8a-20261124b`) | [k8a-20261124b.md](k8a-20261124b.md) |
| `kcal-20261125d` | K-cal | 2026-11-25T19:16Z … 21:41Z | `1d683b2`, inferred from commit times (newest commit before the run start) — **no tag** | [kcal-20261125d.md](kcal-20261125d.md) |
| `k8b-20261125` | K8b + K8b-x | 2026-11-25T22:22:32Z … 2026-11-26T00:22:36Z (k6 2 h) | `e5f8e4b` (`soak/k8b-20261125`) | [k8b-20261125.md](k8b-20261125.md) |
| `kshut-20261126c` | K-shut + K3 + K5 | 2026-11-26T20:40:02Z … 21:18:54Z | `581e9b8` (`soak/kshut-20261126c`) | [kshut-20261126c.md](kshut-20261126c.md) |

Each per-run report's "Commit" is the commit of its tag (`git rev-parse
refs/tags/soak/<run>^{commit}`; K-cal: not recorded), HEAD only as "generated
at" (`+dirty` while `testing/k8s` has uncommitted changes); its image digests
are read from the live demo Deployments, whose tag equals the run's. They
were not recorded at run time; the Harbor check under "Code freeze" proves
they are the digests that ran (tags pushed before K8a, no re-push). Demo image tag in every run: `7080d19` (`state.json`), equal to
`demo-tag.sh` at every tag and at HEAD. Raw output is in
`testing/k8s/soak/runs/<run>/` (git-ignored).

Conditions of every result: `deployment.environment.name=dev` only (AG5),
ambient mesh without waypoint or mesh tracing (AG10), plaintext agent-only
Collector copy `soak-agent` (AG1, AG2), the homelab Prometheus (AG4).

## Verdicts per language and check

Legend: PASS; FAIL; REPORT-ONLY (measured, no verdict by rule or ruling);
UNMEASURED (no data for the verdict); UNQUALIFIED (the tool's verdict: the
measurement exists, a precondition for judging it failed).

| Check (run) | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| K8a passive, S-D5 rules, 3 containers (`k8a-20261124b`) | PASS (AG20) | PASS (AG20) | PASS (runtime n/a, AG12; AG20) | PASS (AG20) |
| K-cal fixed-family k, 3 services (`kcal-20261125d`) | FAIL (excluded, named; AG17) | PASS | PASS | PASS |
| K8b copy fixed families, 3 services (`k8b-20261125`) | UNQUALIFIED (tool); report-only by ruling (AG17) | PASS (exact) | PASS (exact) | PASS (exact) |
| K8b gateway cross-check, recorded t2 = k6 end + 120 s | UNQUALIFIED | DUPLICATES / UNQUALIFIED ¹ | DUPLICATES / UNQUALIFIED ¹ | DUPLICATES / UNQUALIFIED ¹ |
| K8b gateway cross-check, t2 = k6 end + 16 s | UNQUALIFIED | counts exact ² | counts exact ² | counts exact ² |
| K8b drain (send = process) | UNQUALIFIED | PASS | PASS | PASS |
| K8b api → backend failed share | REPORT-ONLY | PASS | PASS | PASS |
| K8b secret canary (25 sources) | UNMEASURED ³ | UNMEASURED ³ | UNMEASURED ³ | UNMEASURED ³ |
| K8b SR9 orphans (0 orphans in 276 traces) | UNMEASURED | UNQUALIFIED | UNMEASURED | UNQUALIFIED |
| K8b SR10 parity (cross-language) ⁴ | FAIL: 44 waiting for rows, 7 AG18 / AG19; AG16 measured gap | FAIL: 51 waiting, 2 AG14, 7 AG18 / AG19; AG16 UNMEASURED | FAIL: 54 waiting, 6 AG18 / AG19; AG16 UNMEASURED | FAIL: 34 waiting, 6 AG15, 8 AG18 / AG19 |
| K8b per-severity log counts (AG6) | REPORT-ONLY | REPORT-ONLY | REPORT-ONLY | REPORT-ONLY |
| K-shut old-process count (`kshut-20261126c`) | REPORT-ONLY | PASS | PASS | PASS |
| K-shut exit within grace (15 s), code 0 | PASS (−0.04 s ⁵) | PASS (0.84 s) | PASS (3.74 s) | PASS (0.61 s) |
| K-shut canary, demo and deleted-pod logs | PASS (0 lines scanned; the apps write no stdout/stderr) | PASS (0 lines scanned; the apps write no stdout/stderr) | PASS (0 lines scanned; the apps write no stdout/stderr) | PASS (0 lines scanned; the apps write no stdout/stderr) |
| K3 identity, nonce roll, 3 services | PASS | PASS | PASS | PASS |
| K3 identity, shut roll (api) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) | REPORT-ONLY (PASS) |
| K5 labels, 3 services | PASS | PASS | PASS | PASS |
| K10 / K10b failure modes | not run (AG13) | not run (AG13) | not run (AG13) | not run (AG13) |

1. DUPLICATES +14 on `POST /orders` and `demo.order.accept`, +10 to +14 on
   the send / process and RPC families, identical in the three languages:
   the trap restored the demo 9 s after k6 ended, so the restored pods'
   normal traffic reached the gateway inside (t1, t2]. The copy was not
   affected (the restored pods do not export to it). Fixed in `1ac972b`.
   Source: `runs/k8b-20261125/soak-count.json` (recorded with
   `kcal-20261125d/soak-cal.json`, before the k = 0 fix).
2. Re-derived 2026-11-26 with `verify.py soak count --output
   runs/k8b-20261125/soak-count.t2-k6end+16s.json` (read-only,
   `--kcal soak-cal.r5.json`): every gateway family equals its expected
   count (19 200, 17 280, 13 440; drain 13 440 = 13 440) in the three
   languages; the tool's verdicts are UNQUALIFIED only because the flat
   `workers.json` (built after the trap, defect 2 of K8b) makes the live
   pods the restart check, and those pods were replaced by later runs.
   `soak-extras.json` uses the same t2.
3. No hit in 25 sources (every Loki stream of both namespaces, the four
   Collector containers, 2 382 fetched span values, the k6 log, the output);
   UNMEASURED because the window's demo container logs were not saved (run
   before trap step 1b). `kshut-20261126c` saved them: 0 lines in the 12
   demo and 4 deleted-pod logs (the apps write nothing to stdout or stderr
   under OTLP). K8a and K-cal were not scanned. Two limits: `kubectl logs`
   returns only the container's current log file, so a file the kubelet had
   rotated is not scanned; and the SDK error-text path under export failure
   (where a header could leak) was not exercised — the failure modes are
   K10, deferred as AG13.
4. SR10 is one verdict over the four languages: 354 items, 174 documented,
   173 FAIL, 7 UNMEASURED, judged against the allowlist before the owner
   rulings. Re-judged 2026-11-27 offline with `verify.py soak extras --run
   k8b-20261125 --rejudge runs/k8b-20261125/soak-extras.json --output
   runs/k8b-20261125/soak-extras.rejudge-20261127.json` against the current
   `testing/k8s/soak/sr10-gaps.json`: **254 documented, 16 UNMEASURED,
   84 FAIL**.
   - Documented: 174 runtime families plus 80 items matched by `accepted`
     entries (75 of 2026-11-26, the 2 Redis `connect` spans, the 4 demo
     start-up commands; the item and entry counts differ by one).
   - UNMEASURED: the 7 recorded by the traffic rule, incl. the AG16 item;
     and 9 worker `traces_span_metrics_*` label keys (`error_type`,
     `http_request_method`, `http_response_status_code` × calls / duration
     count / sum, missing in Python, Node.js, .NET), UNMEASURED by owner
     ruling 2026-11-26: these keys belong to HTTP CLIENT spans that only the
     Go worker emitted. They are `unmeasured` entries in the allowlist,
     scoped to this run (`runs: ["k8b-20261125"]`), which the tool honours
     only for that run id.
   - FAIL, 84 items: 27 items matched by `proposed` entries (31 entries)
     and 39 by `needs-row` entries (23 metric + 16 span), waiting for their
     rows (A50); 18 accepted gaps (AG14 Python DB duration metric 2, AG15
     .NET DB duration attributes 6, AG18 SQL query span names 8, AG19 Go
     HTTP client span name 2). Per-language counts in the table are by
     missing language.
   - AG16 (Go `http.client.request.duration` without `error.type`) is a
     measured gap in Go, confirmed from source: otelhttp v0.72.0
     `internal/semconv/client.go:175-178` puts `error.type` on the spans,
     `:240-264` / `:281-284` build the metric without it; 434 failed of
     1 448 Go worker → api calls. Python and Node.js are UNMEASURED (no
     traffic for the metric).
5. `finishedAt` has whole-second resolution, so an exit time is ±1 s; the
   check accepts −1 s < took (`4c56659`).
6. Report-only parity observation: the api ERROR record counts differ by
   language in `k8b-20261125` (Python 8 637, Node.js and .NET 5 758, Go
   3 023; `severity_number` 17), from the demo's per-language logging.

SR10 span name / kind differences (32, `k8b-20261125`), classified
2026-11-27 by the observability refuter and **ruled by the owner the same
day** (last column):

| Group | Count | Items (role: span name — languages that have it) | Ruling 2026-11-27 |
|---|---|---|---|
| Documented already: Redis `connect` (gaps row "Redis db.operation.name and span names") | 2 | api: `connect` — go, node; worker: `connect` — go, node | `accepted` (owner 2026-11-27: accepted, gaps row "Redis db.operation.name and span names") |
| Can be documented — Go `CLIENT` (`CLIENT SETINFO`) | 2 | api, worker: `CLIENT` — go | `needs-row` (A50 row) |
| Can be documented — `SET` / `SETEX` | 2 | api: `SET` — go, python, node; `SETEX` — dotnet | `needs-row` (A50 row) |
| Can be documented — `XINFO` subcommand naming | 2 | worker: `XINFO` — go, node; `XINFO GROUPS` — python | `needs-row` (A50 row) |
| Can be documented — Python ASGI `http receive` / `http send` INTERNAL spans | 2 | api: `POST /orders http receive`, `POST /orders http send` — python | `needs-row` (A50) + task A59 (`exclude_spans`) |
| Can be documented — Node.js express `request handler` | 1 | api: `request handler - /orders` — node | `needs-row` (A50 row) |
| Can be documented — SQL connection spans per language | 5 | backend: `CONNECT demo_dotnet` — dotnet; `connect` — python; `pg-pool.connect`, `pg.connect` — node; `sql.connector.connect` — go | `needs-row` (A50 row) |
| Can be documented — Go XSAM `sql.rows` / `sql.conn.reset_session` | 2 | backend: `sql.rows`, `sql.conn.reset_session` — go | `needs-row` (A50 row) |
| Real gap, fix after the freeze — SQL query span names (none uses `db.query.summary` / `db.collection.name`; Python `INSERT demo_python` has the `{op} {target}` form with `db.namespace` as the target; .NET `postgresql` is the last-resort fallback; Node.js `pg.query:-- demo_node` comes from the schema's leading SQL comment) | 8 | backend: `INSERT demo_python`, `SELECT demo_python` — python; `pg.query:-- demo_node`, `pg.query:INSERT demo_node`, `pg.query:SELECT demo_node` — node; `postgresql` — dotnet; `sql.conn.exec`, `sql.conn.query` — go | AG18, fix A57 |
| Real gap, fix after the freeze — Go HTTP client span name (otelhttp's default formatter) | 2 | worker: `HTTP POST` — go; `POST` — python, node, dotnet | AG19, fix A58 |
| Tool artefact — demo start-up commands differ per language | 4 | api: `EXISTS`, `XINFO GROUPS` — python; worker: `EXISTS` — python, node; `TYPE` — go | `accepted`, "demo code, per language (DE-D7)" |

Row texts for `docs/site/library/overview.md` "Known emitted-telemetry gaps"
(A50 pass; the refuter's wording, as relayed): Go `CLIENT` SETINFO; `SET` /
`SETEX`; `XINFO` subcommand naming; Python ASGI `http receive` / `http send`
INTERNAL spans; Node.js express `request handler`; SQL connection spans per
language; Go XSAM `sql.rows` / `sql.conn.reset_session`.

## Acceptance (r6.2) item by item

| Item | Verdict | Evidence (run) |
|---|---|---|
| K1 snapshot: runtime-metric names, `exported_instance`, 1 h floor reading, Prometheus PVC | PASS (B1 met 2026-11-27) | `runs/k1-20261123/snapshot.json` (66/66 PASS). Re-run 2026-11-27T14:10Z (`runs/k1-20261127`): 65/65 PASS; the 24 h baseline counters were clean (0 noisy, 0 absent), but a roll-list container started at 2026-11-26T19:01:51Z, so a clean 24 h baseline is readable only from 2026-11-27T19:01:51Z. Re-run 2026-11-27T19:05:18Z (`runs/k1-20261127b`): 65/65 PASS; baseline [2026-11-26T19:05:19Z, 2026-11-27T19:05:19Z] with 0 noisy, 0 absent, 0 n/a, and no roll-list container start inside it (youngest: `tempo-0` at 2026-11-26T19:01:50Z) — **B1 met**. Every window's entry gate passed (`windows.jsonl` valid) |
| K-loop: dry run creates one soak-run object of each kind, the trap deletes exactly those; unit tests | PASS | `soak.py dry-run` PASS (9 objects, 29 seeded untouched), re-run 2026-11-26; the soak loop suite (276 tests) and the demo-side suite (439 tests, incl. `test_soakcount` 102, `test_soakextras` 73, `test_soakident` 19) pass on host `python3 -I` (2026-11-27) |
| K-copy: positive control N sent = counted = accepted; K2 shows the demo pods' `k8s.pod.name` | PASS | `runs/kcopy-20261123d/control.json` (+8 / +2 / +2 / +1 / +2); tasks K-copy note |
| K8a: coverage gate, valid passive window, S-D5 rules, FDs by `exec`, `verify.py demo` at start and end, mesh and platform guard clean | PASS with AG20 (12 h ruling, reduced sensitivity accepted 2026-11-25: a leak stepping less often than every 5 h 15 min can pass; 90 min warm-up vs the 12 h settling; node-worker at 0.89 of its limit, node-worker and dotnet-worker still stepping) | [k8a-20261124b.md](k8a-20261124b.md): 72 rules PASS, 3 n/a (AG12); 721 window reads, 723 guard reads, 0 non-ok, 1 transport retry; lowest hourly coverage 0.9667; `verify.py demo` after the window PASS 56, XFAIL 2, NA 6. The start-of-window `verify.py demo` is not recorded: accepted gap AG20 (owner 2026-11-27; guards and sentinels clean for the 12 h) |
| K-cal: k integral and stable over two repeats or excluded and named; drain and loaded rate recorded | PASS | [kcal-20261125d.md](kcal-20261125d.md): 9 services qualified, Go's three excluded and named; drain 3.029–3.14 msg/s; steps 2/5/10/20 req/s clean → loaded rate 10; rate cap FAIL at 10 (7 msg/s enqueued) → K8b at 4 req/s (owner); step 20 saturated (backlog ≈ 1 500 per language) and the drain wait ended undrained (`drained: false`, 988 s against the planned 900 s, ≈ 1 130 left) |
| K8b: no LOSS / DUPLICATES on fixed families, clean sentinels, drain, service-graph share, canary, SR9, SR10 | NOT MET as written; owner accepted K8b on the copy verdicts (2026-11-26) | [k8b-20261125.md](k8b-20261125.md): copy PASS exact (9 services), sentinels clean (copy and shared gates), drain PASS (3), graph PASS (3); canary UNMEASURED (the SDK error-text path under export failure not exercised: K10 deferred, AG13); SR9 UNQUALIFIED / UNMEASURED; SR10 FAIL (re-judge 254 / 16 / 84: 66 waiting for rows, 18 accepted gaps AG14 / AG15 / AG18 / AG19) |
| K-shut, K3, K5 pass | PASS (Go count report-only) | [kshut-20261126c.md](kshut-20261126c.md): count PASS .NET 3 228 in [2 884, 3 495], Node.js 3 227 in [2 884, 3 547], Python 3 216 in [2 880, 3 499]; exit .NET 0.61 s, Node.js 3.74 s, Python 0.84 s, Go −0.04 s of 15 s (`finishedAt` ±1 s); canary PASS (0 lines scanned; the apps write no stdout/stderr); K3 12/12 + 4/4; K5 12/12 |
| K10 (refused, hung, back-pressure, redirect) and K10b | Accepted gap AG13 (owner 2026-11-25, recorded in requirements and D10 2026-11-26) | tasks.md "Deferred in r6.2" |
| Every failure fixed and re-run, or an owner-ruled accepted gap (AG1–AG20, amended 2026-11-26 and 2026-11-27) | OPEN | K8a start reading: AG20; Go exclusion: AG17 (DE16); SR10 material gaps: AG14 (A54), AG15 (A55), AG16 (A56); K10: AG13. SR10 span names: AG18 (A57), AG19 (A58). Still open: SR10's 66 entries waiting for their rows (A50); K8b canary UNMEASURED; SR9 UNQUALIFIED / UNMEASURED |
| D10 (1) image digests recorded | PASS by Harbor proof | Not recorded at run time; Harbor (read 2026-11-27, anonymous GET) shows all twelve `otel-libs-demo-*:7080d19` tags pushed 2026-11-23T18:38–18:52Z, before K8a started (2026-11-24T14:26:14Z), at the digests the pods run — "Code freeze" below |
| Code freeze held since `soak/<run>`; `0.3.0` differs only in version strings, CHANGELOG, docs, and (corrected 2026-11-26) files that are neither a library nor a demo image input (`testing/`, `tools/`, `.github/`, `mkdocs.yml`, specs) | Freeze PASS; `0.3.0` diff not yet checkable | "Code freeze" below |
| Summary passed the secret scan, committed, refuted, linked from D10 and the CHANGELOG | Scan PASS; D10 link added 2026-11-26; commit, refutation and CHANGELOG link pending | "Secret scan" below |

## Owner rulings in this soak

- 2026-11-24: the soak does not read guard (a) (node-wide ztunnel count;
  other namespaces' completed jobs broke `k8a-20261124a`).
- 2026-11-24: K8a is 12 h = 90 min warm-up + 10 h 30 min judged (was 30 h,
  K0e-1); 2026-11-25: the PASS is accepted with the reduced sensitivity
  (S-D5, SR15 amended); reversal: a 30 h re-run.
- 2026-11-25, "Enxuto": K-cal runs only what K8b and K-shut consume (new
  task K-cal-d); K10 + K10b deferred to after `0.3.0` final as AG13.
- 2026-11-25: K8b at 4 req/s per language (floor(drain / 0.7)).
- 2026-11-26: K8b accepted on the copy verdicts.
- 2026-11-26: SR10 allowlist — the 75 `proposed` entries with an existing
  gaps row are `accepted`; 31 `proposed` without a row and 23 `needs-row`
  wait for their rows (A50 docs pass); the material gaps are documented in
  A50 and fixed after K11: A54 Python DB duration metric, A55 .NET DB
  duration attributes, A56 Go HTTP client `error.type`; SR10 of
  `k8b-20261125` stays FAIL with the cause recorded.
- 2026-11-26: the guard (f) question (`up == 1` during the K10
  back-pressure flip) is deferred with AG13.
- 2026-11-26: Go stays report-only in this soak; the Go demo interval cap is
  demo task DE16, after the freeze, then a Go K-cal and K8b.
- 2026-11-26: CI runs the soak loop tests (`a0b37b7`).
- 2026-11-26 (K11): AG14 = A54, AG15 = A55, AG16 = A56, AG17 = DE16
  accepted, each fixed after the freeze; AG13 and AG14–AG17 recorded in
  requirements "Acceptance (r6.2)", "Accepted gaps" and D10; D10 rule (2)
  corrected (tooling, CI, `mkdocs.yml` and specs may change); the A56
  item is UNMEASURED, not FAIL; the 9 worker label-key items are
  UNMEASURED; the 32 span differences go to the observability refuter.
- 2026-11-27: on the refuter's classification of the 32 span differences —
  AG18 (8 SQL query span names, fix A57) and AG19 (2 Go HTTP client span
  names, fix A58) accepted; 16 documentable items `needs-row` in
  `sr10-gaps.json` (incl. the Python ASGI pair, plus task A59); the 4 demo
  start-up commands `accepted` ("demo code, per language (DE-D7)").
- 2026-11-27: the 2 Redis `connect` span items confirmed `accepted`
  (gaps row "Redis db.operation.name and span names").
- 2026-11-27: the missing start-of-window `verify.py demo` of K8a is
  accepted gap AG20 (the end-of-window check passed; guards and sentinels
  clean for the 12 h).
- 2026-11-30: .NET freeze opened for C20–C23 with a .NET-only re-soak;
  run `dn-k8b-20261130` (started 20:50:46Z) stopped on the owner's order at
  21:09Z before t2, no verdict.
- 2026-11-30 (later): A54–A59, demo DE16–DE22 and .NET C0 move before
  `0.3.0` final; one combined four-language re-soak on the final commit
  replaces the .NET-only re-soak and supersedes this summary as the D10
  evidence (order K-cal → K8b + K8b-x → K-shut + K3 + K5 → K8a 2 h, K-cal
  re-run in full, the Go interval refusal lifted with DE16, SR10 re-judged
  with AG14–AG19 expected to close); contract D10 correction to rule (2) of
  that date, soak requirements "Evidence (r6.2)" note of that date.

## Platform findings

- Tempo blocklist poll failed from 2026-11-25T16:23Z on two zero-byte blocks
  (moved aside, not deleted), so only the live store (about 20 min) was
  queryable; fixed by the platform session 2026-11-26.
- `tempo-0` OOMKilled at 2026-11-26T15:53:35Z by unthrottled trace-by-ID
  reads of the first `extras` run; the platform raised Tempo's memory limit
  to 4 GiB (platform commit `085be8f`, owner approval). The tool now reads
  Tempo sequentially at ≤ 10 reads/min with a working-set stop (3 GiB
  default, `98dfd8e`); the K8b-x run peaked at 0.659 GiB.
- Go demo worker: `demokit.EnvSeconds` returns the 5 s default for any value
  above 3600 (`go/demo/internal/demokit/demokit.go:128`), so Go drove every
  5 s in K-cal (21 600 s requested) and K8b (10 800 s). Measured in K8b:
  `k8b-20261125/soak-extras.json` `.graph.go.worker_api_growth.total` =
  1 448 worker → api calls over 7 249 s, one per 5.006 s. Inferred for
  K-cal: in all 12 Go cells (both repeats) the copy delta beyond k × N is
  constant (api 129–142, backend 64–72, worker 25–28 spans per ≈ 188 s
  repeat), independent of scenario and class; one drive per 5 s is ≈ 37
  drives per repeat, of which the 7/10 `ok` mix gives ≈ 26 `ok` orders. Fix
  is DE16 (AG17).

## Watch list (K8a, `k8a-20261124b`)

| Container | Signal | Measured |
|---|---|---|
| node-worker | RSS stepped until about 7 h, flat at 58.4 MB from 22:16Z | full-span slope 513 994 B/h = 0.89 of its limit 579 502; second half 53 892 B/h |
| dotnet-worker | RSS stepped until about 8 h | full-span slope 97 478 B/h of limit 509 829; second half −799 387 B/h |
| dotnet-api | thread-pool threads 4 ↔ 5 noise | slope 0.0097/h, second half 0.023/h, limit 0.19/h |
| python-backend | threads, one step | slope 0.124/h of limit 0.19/h, second half 0 |

Observability scoring of K8a: Go 9.5, Python 9, Node.js 6.5, .NET 8.
Reversal (S-D5): any container failing or ending above 0.9 of a limit in a
later window, or a release needing the SR4 leak claim → K8a at 30 h.

## Tooling defects found during the soak

| Found in | Defect | Fix |
|---|---|---|
| `k8a-20261123a` | one API-server `connection reset by peer` made a guard read blind and ended the window | `592526e` (transport retries, `retries` / `retry_error` in `guard.jsonl`) |
| `k8a-20261124a` | guard (a) mismatched on completed jobs of other namespaces | `f2b34b6` (guard (a) not read, owner ruling) |
| `k8a-20261124b` verdict | `--judged 10h30m` rejected; only `630m` parses (`verify._duration`) | not fixed; documented workaround |
| `k8a-20261124b` verdict | coverage written only on a failure; the hourly bins missed the last partial hour | `11088cc` |
| K-cal attempts | guard (c) counted monitoring scrape refusals outside the run path | `17ba1a8`, `6521270` |
| K-cal attempts | demo PostgreSQL init check refused `demo.sh apply` after node reboots | `c3e2bb9` |
| `kcal-20261125b` | a k6 container that exited 0 at the pull allowance invalidated the window (phase B lost) | `1d683b2` |
| `k8b-20261125` | trap restored the demo before the quiesce (gateway DUPLICATES); `workers.json` built after the trap; no k = 0 for absent families | `1ac972b` |
| `k8b-20261125` (K8b-x) | the k6 reservoir gate was global, so Go and Node.js logged no record; demo container logs not saved by the trap | `cc9cdf9` (per-scenario reservoir, trap step 1b) |
| K8b-x first run | unthrottled Tempo reads OOMKilled `tempo-0` | `cc9cdf9` (rate and memory guard), `98dfd8e` (3 GiB stop) |
| K8b-x | allowlist test did not accept owner-accepted entries | `fd74225` |
| `kshut-20261126` | guard (c) at the deletion, k6 timestamp offset, log save overwrite, K3 query HTTP 422 | `64aa719` |
| `kshut-20261126b` | guard (h) summed copy series; a hook worker interval above Go's 3600 s cap accepted | `581e9b8` |
| `kshut-20261126c` | exit check ignored `finishedAt`'s whole-second resolution | `4c56659` |
| K11 (this page) | `verify.py soak report` wrote HEAD at generation as "Commit", not the soaked commit; no image digests (no `snapshot.json` in the run directories) | uncommitted: Commit from the tag (`git rev-parse --verify`) or `state.json`, a missing tag named, HEAD as "generated at" (`+dirty`); digests from `snapshot.json`, else `state.json`, else the live demo Deployments only at the run's tag (pods by selector, container by name, same repository; kubectl errors degrade to "not recorded"), with the re-push caveat; `soak.py` records `commit`, `dirty` and the demo digests in `state.json`; case-insensitive canary / token scan; heuristic candidate rows labelled (`soakcount.py`, `soak/soak.py`; tests in `test_soakcount.py`, `soak/test_loop.py`) |
| K11 (this page) | SR10 could not reproduce owner-ruled UNMEASURED items, nor re-judge a saved run | uncommitted: allowlist status `unmeasured`, honoured by `parity_items`; `verify.py soak extras --rejudge` (offline; `soakextras.py`, tests in `test_soakextras.py`) |

## Code freeze (K11, K0e M4)

`git diff soak/<run>..HEAD` and `git diff soak/<run>` (working tree) over
`testing/k8s/demo/demo-tag.sh`'s input list (with and without its `*.md`
exclusion) and over `go python nodejs/packages dotnet`: **empty for all
three tags** (`soak/k8a-20261124b`, `soak/k8b-20261125`,
`soak/kshut-20261126c`), checked 2026-11-26 at HEAD `7252420`.
`demo-tag.sh` is unchanged since each tag and prints `7080d19` at each tag
and at HEAD. K-cal ran at `1d683b2` without a tag; the same paths are
unchanged from it to HEAD. The tags are on origin.

Running images (read-only `kubectl get deploy` and pod `imageID`,
2026-11-26, after `kshut-20261126c`): all twelve demo Deployments run tag
`7080d19` = `demo-tag.sh` at every soak tag. Digests were not recorded at run
time (K-D16 gap above). Harbor proof (D10 rule 1), read 2026-11-27 with
anonymous GETs of `/api/v2.0/projects/development/repositories/<repo>/artifacts/7080d19`:
for all twelve repositories the artifact digest equals the live one below,
and the `7080d19` tag's push time (2026-11-23T18:38:01Z … 18:51:53Z; the
`python-worker` artifact itself is from 2026-11-19, re-tagged 2026-11-23) is
before K8a started (`k8a-20261124b` `state.json` `started` =
2026-11-24T14:26:14Z). No mismatch. The digests:

| Image (`:7080d19`) | Digest |
|---|---|
| `otel-libs-demo-go-api` | `sha256:88ef3d34c2118f5f8d985e2d3ec839b823b85bbd0ea2c0dd79ffee3adc563c31` |
| `otel-libs-demo-go-backend` | `sha256:c3b7ea1d905301b7f8657c99d9d061b1d58d448d6b502bbb5b6d6e3472e7d4e6` |
| `otel-libs-demo-go-worker` | `sha256:b00431a47df468ac748bfc5709b392578f5abadd8a4bc37fc5520e9e70a85a2c` |
| `otel-libs-demo-python-api` | `sha256:e5b394b752356d2769aa6e2262ec769fd93c9cc38b9015873a8eb40e4feb774d` |
| `otel-libs-demo-python-backend` | `sha256:8a1e0ce4e8559fc632c29fbfb28148b31b19be37340ebf453cd4d2da7420f3cc` |
| `otel-libs-demo-python-worker` | `sha256:4de4df46cdf4a821ca115f0655fe74c9f402eae2761921829949b10c163689ee` |
| `otel-libs-demo-node-api` | `sha256:c7d88935477a09d04cbf04d013383b641653dd2bbe30c6f447b428a4dbdffc28` |
| `otel-libs-demo-node-backend` | `sha256:a8bacc17a43b846138840940f851c0cd5251a4dbec194b7a730a06b5385a7837` |
| `otel-libs-demo-node-worker` | `sha256:15ca078017ced14a6951fb3a5d0dce0bd0735057a1401074c48207477154cd9f` |
| `otel-libs-demo-dotnet-api` | `sha256:d720adc6ee6433b737393ff7c95e705aa2e203c45a2f1f5414b1a55677cc8d78` |
| `otel-libs-demo-dotnet-backend` | `sha256:ec35f5ff0a11b9d3e4670b245e59c817299823b58b6a3767a69eae408a2ecc89` |
| `otel-libs-demo-dotnet-worker` | `sha256:2f45bf09dc3497fa1afe627088a2839ea2d0c5bcfa52b6d5a2d383b3d080fd22` |

Outside the freeze paths, HEAD and the working tree differ from the tags in
tooling, CI and site config only: `testing/k8s/` (soak tools and tests),
`.github/workflows/ci.yml`, `.github/workflows/docs.yml`, `mkdocs.yml`,
`tools/regen_index.py`, `tools/tests/test_spec_tools.py`.

## Secret scan

`verify.scan_secret`, the report writer's patterns (auth value, URL
userinfo), each run's canary (read by the tools) and the fakeotlp redirect
token (`soakcount.FAKEOTLP_TOKEN`), case-insensitive, over the four reports,
this page and `sr10-gaps.json`: 0 hits (counts only), final run
2026-11-27T14:27Z.

## Contradictions with the recorded notes

Found at K11 and resolved by the owner's rulings of 2026-11-26 (dated notes
in requirements, tasks, config-contract D10 and A56):

1. AG13 existed only in tasks.md → recorded in requirements and D10 with
   AG14–AG17.
2. 41 SR10 FAIL items without an entry → 9 worker label-key items
   UNMEASURED (traffic rule); 32 span differences classified and ruled 2026-11-27 (table above).
3. A56 "stays FAIL" → the item is UNMEASURED in `k8b-20261125`; A56 row,
   K8b-x note and the allowlist note corrected.
4. The report's "Commit" and missing digests → tool fixed, reports
   regenerated.
5. D10 rule (2) vs. tooling and CI changes since the tags → rule corrected.
6. K8a start-of-window `verify.py demo` → accepted gap AG20 (owner
   2026-11-27). K1 24 h baseline (B1) → re-run 2026-11-27T14:10Z: NOT MET (a
   roll-list container start at 2026-11-26T19:01:51Z); re-run
   2026-11-27T19:05Z (`runs/k1-20261127b`): **met** — 24 h clean, 65/65.
