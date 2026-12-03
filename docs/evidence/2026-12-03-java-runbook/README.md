# Runbook Java section: command transcripts

Transcripts for the commands of the `## Java implementation` section of `docs/runbook.md` (between
`<!-- java-runbook -->` and `<!-- /java-runbook -->`). Check, from the repository root:
`python3 -B docs/evidence/2026-12-03-java-runbook/check.py`. It checks each section command against its transcript; for
the lab runner commands also the attempt record (runner, label, verdict, exit code, output directory, and the image
set of each service against the command's options) and the ledger's start and end lines for that attempt; and that
the code fingerprint below equals the working tree's. On a later tree whose code differs, `--archive-only` skips that
last comparison.

## Tree and host

- Tree: java-track `af5609370109f24ced88f4f64bcc78855397e9c7`, code fingerprint
  `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c` (`java/scripts/labkit.py` `fingerprint`: every
  tracked and untracked non-ignored file except `docs/` and `README.md`). The commands ran from a clean checkout of
  that commit (`host-state.txt`: `git_dirty_files: 0`), so the package's own files, which are all under `docs/`, do not
  change the fingerprint; the same value was computed before and after the runs, and on the package's tree.
- Machine label `home-ubuntu x86_64 nproc 32` (13th Gen Intel Core i9-13900K, 123 GiB), kernel 7.0.0-42-generic,
  Docker 29.10.1, OpenJDK 25.0.5.1, Go 1.26.8, Maven 3.9.16, Python 3.14.4. `host-state.txt` is
  `java/scripts/host-state rb-runbook`, taken at 2026-12-03T16:56:55Z before the first command (load average 5.88,
  6.17, 5.42; other projects' containers listed as neighbours).
- One command at a time, under the project's acceptance lock; the lab runners also took their own host lock
  (`/tmp/frj-docker-lab.lock`), and the image build command takes it explicitly.
- Local paths: the repository root is written `<repo>`, other home directories `~`.

## Commands

Each transcript in `commands/` starts with the section's command (`# runbook:`), the mode, the working directory and
the start time, then `$ <executed command>`, the combined stdout and stderr, and ends with the finish time and the exit
code. Mode `config-check` is used only for the compose demo's `up` and `down` lines: the demo binds fixed host ports
(8080-8083, 9090-9092, 3000, 3001, 4317, 4318), so on the shared build host the same compose files were checked with
`config -q` instead.

| # | Command | Mode | Exit | Transcript |
|---|---|---|---|---|
| 01 | `java/scripts/mvn -B -DskipTests package` | run | 0 | `commands/01-mvn-package.txt` |
| 02 | `flock /tmp/frj-docker-lab.lock python3 scripts/build-docker-lab.py --image-set java --output build/docker-lab-java` | run | 0 | `commands/02-build-java-images.txt` |
| 03 | `docker image ls 'fleetrelay-java-*'` | run | 0 | `commands/03-image-ls.txt` |
| 04 | `cp deploy/compose/.env.example deploy/compose/.env` | run | 0 | `commands/04-env-file.txt` |
| 05 | `docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml up --build -d` | config-check | 0 | `commands/05-demo-up.txt` |
| 06 | `docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml down` | config-check | 0 | `commands/06-demo-down.txt` |
| 07 | `java/scripts/lab-run --label rb-java --image-set java --build --ledger build/lab-ledger.jsonl` | run | 0 | `commands/07-lab-run-java.txt` |
| 08 | `java/scripts/lab-run --label rb-mix --image-set go --service gateway-b=java --service device-sim=java --build --ledger build/lab-ledger.jsonl` | run | 0 | `commands/08-lab-run-mix.txt` |
| 09 | `java/scripts/lab-failover --label rb-failover --gateway-a go --gateway-b java --rest java --build --ledger build/lab-ledger.jsonl` | run | 0 | `commands/09-lab-failover.txt` |
| 10 | `java/scripts/console-e2e --label rb-console --image-set java --build --ledger build/lab-ledger.jsonl` | run | 0 | `commands/10-console-e2e.txt` |

`03-image-ls.txt` also lists other `fleetrelay-java-*` tags that already existed on the host; the four `:candidate`
images are the ones command 02 built.

## Lab attempts

`attempts/<label>.run.txt` is each passing attempt's `run.json` (the runner's attempt record: services and image sets,
image ids, scenarios or decision, provenance, cleanup, code fingerprint), copied as text because `.gitignore` excludes
`*.json` under `docs/evidence/` outside the directories it lists. `attempts/ledger.txt` is the private ledger
`build/lab-ledger.jsonl` (start and end line of every attempt on this tree). Each lab runner waits for the host lock
before it starts, so an attempt's start can be later than its command's start in the transcript.

| Label | Runner | Services | Start (UTC) | Verdict |
|---|---|---|---|---|
| rb-java | lab-run | all five lab services java | 2026-12-03T17:06:08.988583Z | passed, 8 of 8 scenarios |
| rb-mix | lab-run | control-api, gateway-a, dispatcher go; gateway-b, device-sim java | 2026-12-03T17:07:36.482413Z | passed, 8 of 8 scenarios |
| rb-failover | lab-failover | gateway-a go, gateway-b java; control-api, dispatcher, devices java | 2026-12-03T17:09:09.981110Z | passed |
| rb-console | console-e2e | java set (console image go/web) | 2026-12-03T17:10:20.798589Z | passed |

## Superseded runs

Two earlier runs of the same section on older trees are kept under `superseded/<tree>/`, with the same layout
(`commands/`, `attempts/`, `failed/`, `host-state.txt`); `check.py` reads only the top-level `commands/` and
`attempts/`.

### `superseded/489f533/`: java-track `489f533`, code fingerprint `35cb3cf4…ad23`

All ten commands, 2026-12-03 11:53Z to 12:25Z. Commands 01 to 06 and 08 to 10 exited 0 (`rb-mix` 8 of 8, `rb-failover`
and `rb-console` passed). Command 07 failed twice, 30 minutes apart, with the same signature. The first attempt's
output directory was moved aside (the runner refuses a used one) and the same command was run again; nothing else
changed. `failed/07-lab-run-java.attempt1.txt` is the first transcript, its `commands/07-lab-run-java.txt` the second;
`failed/rb-java-attempt1/` and `failed/rb-java-attempt2/` hold each attempt's `run.json` (as `run.txt`), `lab.log`,
`raw/reliability.json` and `raw/reliability-failure.json` (as `.txt`), cleanup log and host state.

Signature, the same in both attempts: run.json verdict failed, failed step `lab`, lab exit 1; `reliability.txt` lists
exactly the first four scenarios (`container_deployment_and_idempotency`, `simulator_crash_after_persist_before_ack`,
`gateway_sigkill_accepted_command_recovery`, `redis_pause_and_recovery`), each `passed`;
`reliability-failure.txt` is `TimeoutError: timed out`; the last traceback in `lab.log` goes through
`scripts/verify-docker-lab.py` line 240 (`completed(api, cid)` after the PostgreSQL SIGKILL and restart, right before
`record('postgres_sigkill_committed_command_recovery', ...)`), `completed()` line 126 and `http()` line 71. The
cleanup removed the compose project both times.

This was the stall of the Java control-api after a PostgreSQL restart under the full lab (it did not answer
`GET /v1/commands/<id>` within the lab's 3 s client timeout), the signature
`docs/evidence/2026-12-03-phase3-java-image-readiness/README.md` describes for the same cell. Phase-3 package P3-20
fixed it (`docs/java-port/phase3/P3-20.md`, evidence `docs/evidence/2026-12-03-phase3-pg-restart/README.md`). It was
not a fault of the runbook command or of the lab scripts; the command stayed unchanged and passed on the trees below.

### `superseded/e8c8c42/`: java-track `e8c8c42` (P3-20), code fingerprint `eabafe8f…01dd`

Started 2026-12-03T16:46:03Z. Commands 01 to 07 exited 0; `rb-java` passed all eight scenarios, including
`postgres_sigkill_committed_command_recovery` (`attempts/rb-java.run.txt`, start 2026-12-03T16:46:35.747780Z). The run
was stopped while command 08 was waiting for the host lock, before that runner wrote a ledger line or started a
container, because java-track moved to `af56093` (P3-21, a test change that alters the code fingerprint) and the
section is checked against the tree it merges into. No transcript of 08 exists; 09 and 10 did not start. The whole
section was then run again on `af56093` (above).
