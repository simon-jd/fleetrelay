# P5-12 evidence: the lab on the chosen JVM defaults

Document: [P5-12](../../java-port/phase5/P5-12.md). Decision record: [ADR-022](../../adr/022-java-jvm-defaults.md).
Check: `python3 -B check.py` from anywhere, then `java/scripts/evidence-complete p5-12- <this directory>`.

- `defaults.json`: the chosen defaults, the memory comparison behind them, the code fingerprint of the runs, and the
  id and size of every Java image.
- `before.Dockerfile`: the Dockerfile before the change.
- `runs/<label>/`: the counted attempts, as `java/scripts/lab-run publish` copied them. `superseded/<label>/`: attempts
  that do not count, with their cause in the document.
- `images/`: `docker image inspect` and `PrintFlagsFinal` (one CPU, 256 MiB) of the four Java images of the counted lab
  run.
- `check.py`, `marks.py`: the check, and the module that compares the documents' figures with their sources.

| attempt | start | verdict | counted |
|---|---|---|---|
| `p5-12-st-lab-1` | 2026-12-11T23:20Z | passed | no: the code changed after this run |
| `p5-12-st-matrix-go-1` | 2026-12-11T23:22Z | passed | no: the code changed after this run |
| `p5-12-st-matrix-go-simj-1` | 2026-12-11T23:24Z | passed | no: the code changed after this run |
| `p5-12-st-matrix-java-simg-1` | 2026-12-11T23:25Z | passed | no: the code changed after this run |
| `p5-12-st-fo-gj-rj-1` | 2026-12-11T23:27Z | passed | no: the code changed after this run |
| `p5-12-st-fo-jg-rj-1` | 2026-12-11T23:28Z | passed | no: the code changed after this run |
| `p5-12-st-fo-gj-rg-1` | 2026-12-11T23:28Z | passed | no: the code changed after this run |
| `p5-12-st-fo-jg-rg-1` | 2026-12-11T23:30Z | passed | no: the code changed after this run |
| `p5-12-st-lab-2` | 2026-12-12T01:13Z | passed | yes |
| `p5-12-st-matrix-go-2` | 2026-12-12T01:15Z | passed | yes |
| `p5-12-st-matrix-go-simj-2` | 2026-12-12T01:16Z | passed | yes |
| `p5-12-st-matrix-java-simg-2` | 2026-12-12T01:18Z | passed | yes |
| `p5-12-st-fo-gj-rj-2` | 2026-12-12T01:19Z | passed | yes |
| `p5-12-st-fo-jg-rj-2` | 2026-12-12T01:20Z | passed | yes |
| `p5-12-st-fo-gj-rg-2` | 2026-12-12T01:21Z | passed | yes |
| `p5-12-st-fo-jg-rg-2` | 2026-12-12T01:23Z | passed | yes |
