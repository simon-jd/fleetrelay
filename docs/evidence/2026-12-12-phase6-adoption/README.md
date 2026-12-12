# P6-9 evidence: the kept candidates of P6-2 on in the Java images

Document: [P6-9](../../java-port/phase6/P6-9.md). `python3 -B docs/evidence/2026-12-12-phase6-adoption/check.py`
checks every rule below from the files of this directory and prints the figures.

| path | what it holds |
|---|---|
| `runs/p6-9-st-lab-1` | `java/scripts/lab-run --image-set java --build`: the Java lab on images built from this tree |
| `runs/p6-9-st-matrix-java-simg-1` | the same with the Go device simulator |
| `runs/p6-9-st-fo-gj-rj-1`, `runs/p6-9-st-fo-jg-rj-1` | `java/scripts/lab-failover` with one Go and one Java gateway and the Java control-api and dispatcher |
| `images/` | `docker image inspect` of the Java images of the lab run, taken right after it |
| `shipped/` | load generator runs on the default images and the default memory limits, published by `java/loadgen/selftest/publish` (its own README and checks) |

Rules of `check.py`:

1. Each cell has exactly one counted attempt, and it passed.
2. Every Java image sets `-Dfleetrelay.store.notify-on-create=true`, `-Dfleetrelay.dispatcher.listen-notify=true` and
   `-Dfleetrelay.control-api.terminal-cache=true`, and neither gateway switch.
3. Four open-loop runs at 50 commands per second to 1,000 sessions in the order on, off, off, on: in both pairs,
   created to routed and the whole path have a lower p50 with wake on commit on. The rerun with nothing appended
   (`p6-9-st-lg-default-1`) has a created-to-routed p50 below 50 ms. The first run with nothing appended
   (`p6-9-st-lg-open-1`) ran while the host was busy; it is printed, and no rule uses it.
4. The read run serves every steady read from the cache: no primary-key scan of commands, hit rate 1.
