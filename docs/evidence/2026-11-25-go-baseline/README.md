# Go baseline on home-ubuntu (2026-11-25)

Purpose: today's Go numbers on the machine that will run the Java port comparisons. These are a separate result set from the README's "Experience Bank results" (different environment) and from later Go-vs-Java and Java-before/after sets.

- Source: branch `java-track`. `make verify` / `make test-integration` ran at `2caae25` plus uncommitted lab-parameter edits (no Go source changes); the Docker lab ran at `dee33ed` (lab-parameter commit, Go sources identical to `2caae25`). See `host-state-*.txt` for SHA, machine, versions, load and `docker stats --no-stream`.
- Machine: home-ubuntu, i9-13900K, 32 logical CPUs, 123 GiB RAM, Docker 29.10.1, Go 1.26.8, Linux 7.0.0-42. Shared host: about 20 unrelated containers were running (names anonymised in host-state files); nothing was paused.

| Check | Command | Result | Raw output |
|---|---|---|---|
| Contract, race tests, vet, build | `make verify` | passed up to `web-check`; `npm ci` refused the committed lockfile under npm 11.21.1 (optional `@esbuild/*` entries missing) — pre-existing, not a code failure | `make-verify.log` |
| Console lint/test/build | `java/scripts/web-check` (npm install without writing the lockfile) | passed (1 test file, 1 test) | `web-check.log` |
| Compose config | `make compose-config` | passed | `compose-config.log` |
| Integration (real PostgreSQL 17.6 / Redis 8.2) | `env COMPOSE_PROJECT_NAME=frj-integration make test-integration` | 21 `--- PASS`, 0 `--- FAIL` | `make-test-integration.log` |
| Docker lab, reliability | `python3 scripts/verify-docker-lab.py --phase all` | 8/8 scenarios passed | `lab/reliability.json`, `lab/all-compose.log` |
| Docker lab, paired latency | same run | median of per-run p95 (5 runs × 100 commands each side): 283.2 ms vs 280.2 ms; all 1,000 measured commands succeeded | `lab/performance-summary.json`, `lab/performance.json` |

Important: the lab's latency phase normally compares a pre-optimisation Dispatcher ("baseline") with the current one ("candidate"). The pre-optimisation source tree was not available for this run, so both images were built from the same tree (`python3 scripts/build-docker-lab.py --baseline .`). The paired result is therefore an **A/A noise floor** for this host (per-pair p95 differences -2.43% / +5.88% / +10.52% / -12.86% / -2.28%; the median-of-run-p95 difference is 1.08%, 283.22 ms vs 280.15 ms; per-run p95 range 276–322 ms), not a reproduction of the README's 532 → 271 ms comparison. That 1.08% median gap is smaller than the smallest per-pair difference (2.28%) and does not separate the two identical images from host noise. Images: `lab-build/image-builds.json`; the previous 2026-09-07 baseline image was kept as `fleetrelay-lab-dispatcher:baseline-2026-09-07` and not used.

Lab parameters: 4 simulated devices, 25 measured commands per device per run after 4 warm-up commands per device, client poll interval 20 ms, simulator adapter delay 25 ms, every application container 1 CPU / 256 MiB, read-only root, non-root.
