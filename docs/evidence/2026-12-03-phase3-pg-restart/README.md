# P3-20: Java control-api after a PostgreSQL SIGKILL and restart under the full lab

Package doc: [docs/java-port/phase3/P3-20.md](../../java-port/phase3/P3-20.md). Check: `python3 -B
docs/evidence/2026-12-03-phase3-pg-restart/check.py` from the repository root (add `--current` on the package's final
tree). Every number below is recomputed by check.py from the files in this directory.

## Symptom

In the all-Java lab, scenario 5 `postgres_sigkill_committed_command_recovery` (scripts/verify-docker-lab.py:226-240)
SIGKILLs the `postgres` container, asks /readyz once, runs `compose start postgres`, waits for `SELECT 1`, then polls
`GET /v1/commands/<id>` with a 3 s client timeout it does not catch. Java's control-api did not answer that GET within
3 s in 7 of the 12 debugging runs below (lab exit 1 with `TimeoutError: timed out`); Go's control-api answers it.

## Cause

1. While the stopped `postgres` container is down (about 0.2 s before `compose start` brings it back), Docker's embedded
   DNS has no answer for the name `postgres`. The first request after the kill finds its pooled connection dead and
   Hikari's single connection creator opens a new one; pgjdbc resolves `postgres` and gets no address.
2. The JDK keeps a failed lookup for 10 s (`networkaddress.cache.negative.ttl=10`, conf/security/java.security of the
   runtime image, `cause/jdk-dns-policy.txt`). For those 10 s every connection attempt fails at once with
   `java.net.UnknownHostException: postgres`, without a packet, although Docker DNS answers again within 0.2 s and
   PostgreSQL accepts `SELECT 1` 0.8 s after the kill. Between attempts the creator sleeps in Hikari's backoff (10 ms
   doubling, 5 s at most). Every request waits for a connection that does not come, and the lab's 3 s GET times out.
3. A lookup only reaches DNS when the JDK's positive cache entry for `postgres` (30 s, the JDK default) has expired.
   control-api resolves the name when its pool opens at start; when the kill comes less than 30 s later, the next
   connection reuses the cached address, PostgreSQL's restarted container has the same address, and the request is
   answered. The device simulator's healthcheck (P3-19) starts the scenarios a few seconds later, which moves the kill
   across the 30 s line; that is why the failure appeared with it.
4. Go's resolver keeps no cache: pgx resolves the name on every dial, and the first dial after the restart succeeds.
5. With the name cache off, a request after PostgreSQL's return could still wait for Hikari's connection creator, which
   sleeps 10 ms doubling to 5 s between failed attempts (fx20-fix-4 below). pgx dials for each acquire that finds no
   idle connection. The package's second change wakes the creator from that sleep when a borrow finds no idle
   connection, and queues a creator task in place of each one the wake ends (Hikari queues one per waiting borrow);
   `it/store-positive`, `it/store-negative` and `it/store-waiters-negative` show the effect (see "Tests").

### Cause runs

Debugging runs, never counted; each is a published lab-run attempt under `cause/runs/<label>/` (raw lab output, the
compose log of every service, run.json with its code fingerprint and the ledger lines). Trees: (a) java-track 61b1123
with P3-19's changes, (b) java-track 1d55d53 (P3-3 merged) with P3-19's changes, (c) the same as (b) plus the debugging
instrumentation in `cause/debug-setup/instrumentation.diff` (Hikari logging at DEBUG, thread names in control-api's
log pattern). "seconds" is the time from control-api's `control-api listening` line (logged right after its pool
opened) to the first pool error it logged after the kill; UnknownHostException lines are only logged at DEBUG (tree c).

| label | tree | verdict | control-api start | first pool error | seconds | UnknownHostException lines |
|---|---|---|---|---|---|---|
| fx19-lab-java-1 | a | failed | 08:17:13.782 | 08:17:46.427 | 32.6 | 0 |
| fx19-lab-java-2 | a | failed | 08:18:07.872 | 08:18:37.781 | 29.9 | 0 |
| fx19-lab-java-3 | a | failed | 08:18:56.315 | 08:19:28.598 | 32.3 | 0 |
| fx19-diag-hc-1 | a | failed | 08:30:42.962 | 08:31:13.698 | 30.7 | 0 |
| fx19-diag-hc-2 | a | failed | 08:31:59.893 | 08:32:29.844 | 30.0 | 0 |
| fx19-diag-hc-3 | a | passed | 08:32:56.181 | 08:33:24.203 | 28.0 | 0 |
| fx19-r2-lab-java-1 | b | passed | 09:01:49.877 | 09:02:17.620 | 27.7 | 0 |
| fx19-r2-lab-java-2 | b | passed | 09:03:08.943 | 09:03:38.613 | 29.7 | 0 |
| fx19-r2-lab-java-3 | b | passed | 09:04:33.818 | 09:05:03.355 | 29.5 | 0 |
| fx20-dbg-1 | c | failed | 09:10:21.113 | 09:10:51.924 | 30.8 | 9 |
| fx20-dbg-2 | c | passed | 09:11:09.877 | 09:11:38.886 | 29.0 | 0 |
| fx20-dbg-3 | c | failed | 09:12:38.447 | 09:13:08.467 | 30.0 | 10 |

Every failed run fails at scenario 5's GET; every failed run's kill came 29.9 s or more after control-api started and
every passed run's 29.7 s or less. fx19-diag-hc-3 was also sent two SIGQUIT thread dumps during the scenario.

### Thread dumps and probes (fx20-dbg-1)

`cause/watch/fx20-dbg-1/` holds what a watcher outside the containers captured (`cause/debug-setup/fx20watch.sh`;
JSON thread dumps with `jcmd <pid> Thread.dump_to_file -format=json` from a JDK container that shares control-api's
process namespace, so the dump includes virtual threads and costs control-api no CPU or memory):

- `watch.log`: PostgreSQL ready (its third "ready to accept connections") at 09:10:52.748; dumps at +0.9, +2.0 and
  +3.0 s.
- `td1.json`, `td2.json`, `td3.json`: in each, the pool's connection creator (`HikariPool$PoolEntryCreator.call`) sleeps
  in Hikari's backoff (`UtilityElf.quietlySleep`) and four requests (`/readyz` pings and the lab's
  `GET /v1/commands/<id>`, `PostgresStore.getCommand`) wait in `ConcurrentBag.borrow`.
- `dns-probe.txt`: `getent hosts postgres` inside control-api every 0.2 s from the kill: no answer (rc=2) at the kill,
  the address again from the next sample on.
- `pg_stat_activity-1.txt`: 3.4 s after PostgreSQL was ready it holds no session of control-api: the sessions listed
  are one other client's (the dispatcher's outbox and leadership queries) and the query itself.
- The compose log of `cause/runs/fx20-dbg-1` shows each failed attempt at DEBUG with its cause
  `java.net.UnknownHostException: postgres` (thrown by `NioSocketImpl.connect` for the unresolved address), the last
  logged one 1.8 s after PostgreSQL was ready; the lab gave up at 09:10:55.916 (raw/reliability-failure.json).

The watcher also sampled `/proc/net/tcp` inside control-api; that file lists only IPv4 sockets and Java's dual-stack
sockets appear in `/proc/net/tcp6`, so those samples showed nothing even in the passed run and were discarded.

### Fix runs

Debugging runs with this package's fix, never counted, published under `cause/fix-runs/<label>/`. Tree (d): tree (b)
plus the fix and the same debugging instrumentation as tree (c). "seconds" as above; "gap" is the time from
PostgreSQL's third "ready to accept connections" to control-api's first new connection after the kill.

| label | verdict | seconds | UnknownHostException lines | gap |
|---|---|---|---|---|
| fx20-fix-1 | passed | 30.0 | 0 | 0.11 |
| fx20-fix-2 | passed | 28.4 | 0 | 0.04 |
| fx20-fix-3 | passed | 28.4 | 0 | 0.21 |
| fx20-fix-4 | passed | 30.9 | 8 | 2.35 |

fx20-fix-4 hit the trigger: its lookups during the outage failed (8 UnknownHostException lines), and it passed. Its
2.35 s gap is Hikari's backoff, not the name cache: the lab's /readyz after the kill waited the full 2 s client timeout,
and PostgreSQL was ready 2.78 s after the creator's first failed attempt. The creator's attempt at 2.57 s had failed
(`the database system is starting up`) and its next came after a 2.56 s backoff, at 5.13 s. These runs were made before
the creator wake (cause item 5), which removes that wait.

## Attempts

Proof runs on the package's final tree: java-track 489f533fef0d8f5e6f7e7a724ce48f127c6de38e (P3-3, P3-10, P3-19 and P3-18
merged) with this package's uncommitted changes,
code fingerprint `eabafe8fe066d5fab3dee7822e84e4d3798cd6aba0b1810dfc35278b2ccf01dd`.
Each attempt was made with `java/scripts/lab-run --label L ... --build --out build/lab-run/L --ledger
build/fx20-attempts.jsonl` (all-Java: `--image-set java`; Go control plane with the Java device simulator:
`--image-set go --service device-sim=java`), the unmodified lab script and P3-19's device-simulator healthcheck, one
after another under the host-wide acceptance lock; published with `java/scripts/lab-run publish` into `lab-run/L/`.
Host state before and after: `host-state-before.txt`, `host-state-after.txt`. "exit" is lab-run's exit code
(run.json `exit_code`).

| runner | label | start | cell | verdict | exit | cause |
|---|---|---|---|---|---|---|
| lab-run | fx20-proof-r3-java-1 | 2026-12-03T13:42:24.850321Z | lab-java | passed | 0 | |
| lab-run | fx20-proof-r3-java-2 | 2026-12-03T13:44:22.444125Z | lab-java | passed | 0 | |
| lab-run | fx20-proof-r3-java-3 | 2026-12-03T13:45:42.474709Z | lab-java | passed | 0 | |
| lab-run | fx20-proof-r3-gosimjava-1 | 2026-12-03T13:47:08.486835Z | lab-go-simjava | passed | 0 | |

### Proof run timing

Seconds from control-api's start to the first pool error after the kill (as in the cause table). Before the fix every
run at 29.9 s or more failed; fx20-proof-r3-java-1 and -3 came at 30.4 and 30.8 s. Whether a lookup actually reached
DNS during the outage is not visible without the debugging log level; the debugging run fx20-fix-4 shows that case
passing.

| label | seconds |
|---|---|
| fx20-proof-r3-java-1 | 30.4 |
| fx20-proof-r3-java-2 | 27.9 |
| fx20-proof-r3-java-3 | 30.8 |

## Tests

Outputs of the package's tests on the final tree (`it/positive`, `it/store-positive`: one run of
`java/scripts/mvn -B -pl control-api -am verify -Dtest='GoDnsTest,PoolCreatorWakeTest'
-Dit.test='PgRestartUnderLoadIT,PoolCreatorWakeIT'`) and of the negative controls, each the same test on the final tree
with its `mutation.patch` applied (`tree.txt` and the summaries name the tree). check.py recomputes each value: for
`PgRestartUnderLoadIT` the outcome and latency in ms of the GET after PostgreSQL's restart; for `PoolCreatorWakeIT` the
ping's latency after the gate opened, with the gap before the creator's last refused dial (its next dial was twice that
away) and the test's limit, and for its multi-waiter case the ms after the gate opened at which each borrow was served
(the last one arrived after the gate opened), how many connections were held at once and the limit; for the unit-test
controls the test that failed.

| value | recomputed |
|---|---|
| positive java command_get | 200 13 |
| positive go command_get | 200 7 |
| negative java command_get | timeout 3002 |
| store-positive ping | 6 (last gap 1281, limit 1000) |
| store-negative ping | 2443 (last gap 1281, limit 1000) |
| store-positive waiters | 60/98/135/173/211 (peak 5, limit 1000) |
| store-waiters-negative waiters | 57/1560/3062/4564/6066 (peak 1, limit 1000) |
| unit noclear | theDialAfterAWakeStartsWithTheWakesInterruptCleared |
| unit wakesdial | aWorkerInsideADialIsNotInterruptedByAWake |

## Superseded attempts

Made on earlier versions of the package's code and not counted; they are under `superseded/lab-run/`, with their host
state in `superseded/proof-r1/` (fx20-proof-*) and `superseded/proof-r2/` (fx20-proof-r2-*). All eight passed.

- fx20-proof-*: code fingerprint `1998aa2cf456ddd3cbb99f6b3c1ce617eb69d238654fb64ff780549a469438f2` (java-track
  0d7d85b with the name-cache change only). The creator wake was added afterwards and P3-18 merged into java-track.
- fx20-proof-r2-*: code fingerprint `7114ab2827b5393644288714b57c57fe4e10e170e72406404c7c0b0c926e4808` (java-track
  489f533 with the first version of the creator wake). The wake was changed afterwards to queue a creator task in place
  of each one it ends.

In the six all-Java runs the kill came 29.8, 29.9, 27.9, 29.9, 28.7 and 28.7 s after control-api started.

| runner | label | start | exit | reason |
|---|---|---|---|---|
| lab-run | fx20-proof-java-1 | 2026-12-03T11:47:30.720106Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-java-2 | 2026-12-03T11:49:18.522054Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-java-3 | 2026-12-03T11:50:44.228571Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-gosimjava-1 | 2026-12-03T11:52:06.580723Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-r2-java-1 | 2026-12-03T12:53:03.813167Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-r2-java-2 | 2026-12-03T12:54:48.380938Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-r2-java-3 | 2026-12-03T12:56:12.497141Z | 0 | passed; code changed afterwards |
| lab-run | fx20-proof-r2-gosimjava-1 | 2026-12-03T12:57:36.555797Z | 0 | passed; code changed afterwards |
