# P4-14 evidence: the lab PostgreSQL health-check race

Result document: [`docs/java-port/phase4/P4-14.md`](../../java-port/phase4/P4-14.md).

| File | What it is |
| --- | --- |
| `failure-excerpt.txt` | Redacted excerpts of the two failed `lab-matrix` cells (P8-1 jobs m07 and m17, tree 1de4797), lines selected by the rule in its header |
| `probe.py` | The probe: one `frj-p414-<random>` postgres container with an init script that holds the socket-only temporary server open; polls the old check, the compose file's check and a TCP query every 100 ms |
| `exit-paths.txt` | The probe's cleanup on SIGINT, SIGTERM and its timeout: container and anonymous volume gone each time |
| `positive/` | The probe on this package's `tests/docker/compose.yml`: `result.json`, `poll.log` (every sample), `container.log` |
| `negative/` | The negative control: the probe on the unmodified file (commit a41e03e), whose check is the old one |
| `startup.py` | Turns one `java/scripts/lab-run` attempt (its run.json, compose log and the project's `docker events`) into the committed summary below |
| `lab-go.json`, `lab-go.tsv` | Go-only lab reliability run on the final tree: verdict, scenarios, image ids, versions, start-up figures; container lifecycle events |
| `lab-java.json`, `lab-java.tsv` | The same for the Java-only run |
| `lab-go-host-state.txt`, `lab-java-host-state.txt` | `java/scripts/host-state` as each lab run saved it (machine label, versions, load); only the first line's absolute interpreter and script paths are shortened |

Commands (repository root):

```bash
python3 -B docs/evidence/2026-12-05-lab-postgres-health/probe.py --out docs/evidence/2026-12-05-lab-postgres-health/positive
mkdir -p build/p414-neg && git show a41e03e4f30ed9004d98062c5790afa9df09ee16:tests/docker/compose.yml > build/p414-neg/compose.yml
python3 -B docs/evidence/2026-12-05-lab-postgres-health/probe.py --compose build/p414-neg/compose.yml --out docs/evidence/2026-12-05-lab-postgres-health/negative
for label in p414-go-1 p414-java-1; do
  set_=${label#p414-}; set_=${set_%-1}
  mkdir -p build/p414-events
  docker events --filter type=container --filter label=com.docker.compose.project=frj-$label --format '{{json .}}' \
    > build/p414-events/$label.jsonl & ev=$!
  sleep 1
  java/scripts/lab-run --label $label --image-set $set_ --ledger build/p414-lab-ledger.jsonl
  sleep 2; kill $ev
  python3 -B docs/evidence/2026-12-05-lab-postgres-health/startup.py --run-json build/lab-run/$label/run.json \
    --compose-log build/lab-run/$label/raw/reliability-compose.log --events build/p414-events/$label.jsonl \
    --out docs/evidence/2026-12-05-lab-postgres-health/lab-$set_
  cp build/lab-run/$label/host-state.txt docs/evidence/2026-12-05-lab-postgres-health/lab-$set_-host-state.txt
done
```

The `docker events` capture for each lab run was started before and stopped after the run. The recorded runs wrote the
ledger and the captures to files in a subdirectory of `build/`; the paths above only choose which ignored files receive
them. The host-state copies' first lines then had their absolute interpreter and script paths
shortened by hand. The raw lab output (`build/lab-run/<label>/`) and the event captures stay in
the ignored `build/` directory; the committed summaries keep only what the result document cites.
