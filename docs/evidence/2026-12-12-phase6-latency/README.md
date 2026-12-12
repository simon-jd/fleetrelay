# Phase 6 and 7: command latency and the status cache, measured (P6-2)

<!-- BEGIN GENERATED -->
### Where the time goes without any switch

50 commands per second, 1,000 sessions. Median of 8 runs, 48,000 commands.

| hop | p50, ms | p99, ms |
|---|---|---|
| due time to REST call | 0.14 | 0.42 |
| REST call to created | 0.52 | 1.16 |
| created to routed (the dispatcher's scan) | 117.5 | 214.0 |
| routed to published in Redis | 36.6 | 215.5 |
| published to received by the device | 2.80 | 6.24 |
| received to acknowledgement sent | 25.2 | 25.6 |
| acknowledgement sent to final status stored | 0.46 | 2.75 |
| whole path: due time to final status stored | 225.8 | 300.9 |

100 commands per second, 1,000 sessions. Median of 6 runs, 72,000 commands.

| hop | p50, ms | p99, ms |
|---|---|---|
| due time to REST call | 0.08 | 0.29 |
| REST call to created | 0.17 | 0.46 |
| created to routed (the dispatcher's scan) | 117.1 | 181.7 |
| routed to published in Redis | 58.1 | 182.3 |
| published to received by the device | 2.70 | 5.49 |
| received to acknowledgement sent | 25.1 | 25.4 |
| acknowledgement sent to final status stored | 0.21 | 1.35 |
| whole path: due time to final status stored | 244.3 | 284.1 |

### The candidates at 50 commands per second

| switch | figure | off | on | difference | noise | verdict |
|---|---|---|---|---|---|---|
| all three | acknowledgement to status p50, ms | 0.46 | 0.50 | +0.09 | 0.23 | within noise |
| all three | acknowledgement to status p99, ms | 2.75 | 3.18 | +0.70 | 1.43 | within noise |
| all three | CPU s per 1,000 commands, Java services and PostgreSQL | 31.1 | 33.8 | +6.49 | 17.4 | within noise |
| all three | created to routed p50, ms | 117.5 | 6.10 | -111.6 | 2.23 | lower |
| all three | created to routed p99, ms | 214.0 | 9.79 | -204.4 | 3.28 | lower |
| all three | whole path p50, ms | 225.8 | 40.0 | -183.2 | 26.0 | lower |
| all three | whole path p99, ms | 300.9 | 48.1 | -248.4 | 23.1 | lower |
| all three | published to received p50, ms | 2.80 | 2.98 | +0.17 | 0.08 | within noise |
| all three | published to received p99, ms | 6.24 | 6.52 | +0.12 | 0.87 | within noise |
| all three | routed to published p50, ms | 36.6 | 4.16 | -28.3 | 16.5 | lower |
| all three | routed to published p99, ms | 215.5 | 7.69 | -207.6 | 2.24 | lower |
| pooled callbacks | acknowledgement to status p50, ms | 0.46 | 0.21 | -0.17 | 0.23 | within noise |
| pooled callbacks | acknowledgement to status p99, ms | 2.75 | 1.64 | -0.59 | 1.43 | within noise |
| pooled callbacks | CPU s per 1,000 commands, Java services and PostgreSQL | 31.1 | 14.3 | -9.86 | 17.4 | within noise |
| pooled callbacks | created to routed p50, ms | 117.5 | 118.4 | +0.55 | 2.23 | within noise |
| pooled callbacks | created to routed p99, ms | 214.0 | 213.4 | -0.21 | 3.28 | within noise |
| pooled callbacks | whole path p50, ms | 225.8 | 202.1 | -17.5 | 26.0 | within noise |
| pooled callbacks | whole path p99, ms | 300.9 | 280.8 | -11.5 | 23.1 | within noise |
| pooled callbacks | published to received p50, ms | 2.80 | 2.75 | -0.06 | 0.08 | within noise |
| pooled callbacks | published to received p99, ms | 6.24 | 5.53 | -0.78 | 0.87 | within noise |
| pooled callbacks | routed to published p50, ms | 36.6 | 20.7 | -8.91 | 16.5 | within noise |
| pooled callbacks | routed to published p99, ms | 215.5 | 213.9 | -1.53 | 2.24 | within noise |
| reclaim off the read path | acknowledgement to status p50, ms | 0.46 | 0.46 | +0.05 | 0.23 | within noise |
| reclaim off the read path | acknowledgement to status p99, ms | 2.75 | 2.79 | -0.00 | 1.43 | within noise |
| reclaim off the read path | CPU s per 1,000 commands, Java services and PostgreSQL | 31.1 | 31.1 | +2.90 | 17.4 | within noise |
| reclaim off the read path | created to routed p50, ms | 117.5 | 117.3 | -0.59 | 2.23 | within noise |
| reclaim off the read path | created to routed p99, ms | 214.0 | 213.9 | +0.11 | 3.28 | within noise |
| reclaim off the read path | whole path p50, ms | 225.8 | 225.6 | +2.51 | 26.0 | within noise |
| reclaim off the read path | whole path p99, ms | 300.9 | 300.9 | +1.45 | 23.1 | within noise |
| reclaim off the read path | published to received p50, ms | 2.80 | 2.82 | +0.03 | 0.08 | within noise |
| reclaim off the read path | published to received p99, ms | 6.24 | 6.42 | +0.19 | 0.87 | within noise |
| reclaim off the read path | routed to published p50, ms | 36.6 | 36.5 | +2.83 | 16.5 | within noise |
| reclaim off the read path | routed to published p99, ms | 215.5 | 215.1 | -0.39 | 2.24 | within noise |
| wake on commit | acknowledgement to status p50, ms | 0.46 | 0.66 | +0.23 | 0.23 | within noise |
| wake on commit | acknowledgement to status p99, ms | 2.75 | 2.93 | +0.20 | 1.43 | within noise |
| wake on commit | CPU s per 1,000 commands, Java services and PostgreSQL | 31.1 | 34.5 | +5.55 | 17.4 | within noise |
| wake on commit | created to routed p50, ms | 117.5 | 6.14 | -111.7 | 2.23 | lower |
| wake on commit | created to routed p99, ms | 214.0 | 9.92 | -204.3 | 3.28 | lower |
| wake on commit | whole path p50, ms | 225.8 | 40.2 | -180.6 | 26.0 | lower |
| wake on commit | whole path p99, ms | 300.9 | 48.3 | -246.6 | 23.1 | lower |
| wake on commit | published to received p50, ms | 2.80 | 2.98 | +0.18 | 0.08 | higher |
| wake on commit | published to received p99, ms | 6.24 | 6.68 | +0.44 | 0.87 | within noise |
| wake on commit | routed to published p50, ms | 36.6 | 4.18 | -27.8 | 16.5 | lower |
| wake on commit | routed to published p99, ms | 215.5 | 7.81 | -207.7 | 2.24 | lower |

### Wake on commit at 100 commands per second

| switch | figure | off | on | difference | noise | verdict |
|---|---|---|---|---|---|---|
| wake on commit | acknowledgement to status p50, ms | 0.21 | 0.24 | +0.03 | 0.11 | within noise |
| wake on commit | acknowledgement to status p99, ms | 1.35 | 1.47 | +0.15 | 1.06 | within noise |
| wake on commit | CPU s per 1,000 commands, Java services and PostgreSQL | 9.41 | 10.1 | +0.74 | 6.93 | within noise |
| wake on commit | created to routed p50, ms | 117.1 | 3.79 | -112.9 | 0.99 | lower |
| wake on commit | created to routed p99, ms | 181.7 | 7.49 | -174.3 | 7.67 | lower |
| wake on commit | whole path p50, ms | 244.3 | 34.9 | -209.4 | 9.77 | lower |
| wake on commit | whole path p99, ms | 284.1 | 42.8 | -247.3 | 31.0 | lower |
| wake on commit | published to received p50, ms | 2.70 | 3.10 | +0.37 | 0.06 | higher |
| wake on commit | published to received p99, ms | 5.49 | 5.34 | -0.06 | 0.80 | within noise |
| wake on commit | routed to published p50, ms | 58.1 | 2.40 | -63.2 | 26.7 | lower |
| wake on commit | routed to published p99, ms | 182.3 | 6.20 | -176.1 | 5.87 | lower |

### The cache under repeated reads of 1,000 finished commands, 200 per second

| switch | figure | off | on | difference | noise | verdict |
|---|---|---|---|---|---|---|
| terminal-status cache | control-api memory, MiB | 205.5 | 205.9 | +2.04 | 9.55 | within noise |
| terminal-status cache | read p50, ms | 0.83 | 0.72 | -0.17 | 0.36 | within noise |
| terminal-status cache | read p99, ms | 1.79 | 1.40 | -0.47 | 0.36 | lower |
| terminal-status cache | primary-key scans of commands in the window | 12,000 | 0.00 | -12,000 | 0.00 | lower |
| terminal-status cache | database transactions per second | 199.6 | -2.42 | -202.1 | 0.40 | lower |

### The cache with 1,000 consoles beside the reads

| switch | figure | off | on | difference | noise | verdict |
|---|---|---|---|---|---|---|
| terminal-status cache | control-api memory, MiB | 224.5 | 224.3 | -0.64 | 14.8 | within noise |
| terminal-status cache | read p50, ms | 0.48 | 0.48 | +0.01 | 0.12 | within noise |
| terminal-status cache | read p99, ms | 1.39 | 1.26 | +0.02 | 0.42 | within noise |
| terminal-status cache | primary-key scans of commands in the window | 23,309 | 11,296 | -12,016 | 86.0 | lower |
| terminal-status cache | console status p50, ms | 226.5 | 228.0 | -0.19 | 27.4 | within noise |
| terminal-status cache | console status p99, ms | 445.1 | 447.0 | +0.00 | 6.40 | within noise |
| terminal-status cache | database transactions per second | 492.9 | 292.6 | -200.4 | 0.99 | lower |

### Decisions by the preregistered rule

| candidate | kept | for | against |
|---|---|---|---|
| terminal-status cache | yes | reads: read p99, ms lower; reads: primary-key scans of commands in the window lower | - |
| pooled callbacks | no | - | nothing it targets is lower beyond the noise |
| reclaim off the read path | no | - | nothing it targets is lower beyond the noise |
| wake on commit | yes | c50: created to routed p50, ms lower; c50: created to routed p99, ms lower | - |

### The window

54 held attempts in 1 exclusive segment(s). 0 other attempt(s).
2443 quiet-window samples with 8 hits.
<!-- END GENERATED -->

- `design.json`: the variants, the order of every block and the keep rules, fixed before the first attempt.
  `prereg.json`: every cell with its options and limits, the image ids, the code fingerprint, and the SHA-256 of the
  design and of the shared code.
- `runs/<label>/`: every attempt of the schedule that left a run record. `superseded/<label>/`: other attempts, such
  as the rehearsal.
- `images/`: `images.json` and the build logs.
- `window/attempts.jsonl`: one row per attempt with its result and cause. `window/` also has the invocations, the
  window events, the host-yield checks, the quiet-window samples and the runner manifest reduced to label and project.
  `window/records/<label>.json` stands for an attempt that left no run record.
- `check.py` judges every attempt again from its record, replays the schedule, joins the hop rows again and recomputes
  every number (`results.json` and the block above). `check.py --write` writes them. `make-prereg.py`, `drive.py` and
  `publish.py` made the files. `common.py` is P5-6's `check.py`.
