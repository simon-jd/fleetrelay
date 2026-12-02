# Commit ids in archived files

The java-track branch history was rewritten once, before its first publication. Intermediate commits lost local-only
content: machine names, paths of local logs that were never committed, some internal wording, the name of an ignored
test-diagnostics directory, and six generated log files. Every commit message, author and date was kept and the final
tree is unchanged, so a published commit differs from its earlier version only in those lines and files, and its id
differs. Markdown documents under docs/ outside the evidence archives that no pin file lists and no evidence check
script reads name the published ids; every other file (raw evidence and its READMEs, pinned or checked files such as
docs/java-port/phase2/P2-15.md, test fixtures and code) keeps every byte, so some of them still name a commit by its
earlier id. This table maps each earlier id that a tracked file still quotes to its published id (same length) and lists
the files that quote it.

| earlier id | published id | quoted in |
|---|---|---|
| `23b157b4b4832a8b024847a05cfc0b4a76bf477b` | `223a05cef01b8cfbf7804785779e996700b02741` | `docs/evidence/2026-11-28-phase2-verify/README.md`, `docs/evidence/2026-11-28-phase2-verify/environment.txt`, `docs/evidence/2026-11-29-phase2-fixture-stability/check.py`, `docs/evidence/2026-11-29-phase2-fixture-stability/environment.txt`, `docs/evidence/2026-11-29-phase2-fixture-stability/http/prepare.sh`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/full-01/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/full-02/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/full-series.jsonl`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/mutation-01/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/mutation-series.jsonl`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-01/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-02/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-03/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-04/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-05/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-06/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-07/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-08/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-09/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-10/run.json`, `docs/evidence/2026-11-29-phase2-fixture-stability/runs/redis-series.jsonl`, `docs/evidence/2026-11-29-phase2-fixture-stability/source.json` |
| `36b0ac854d74031803fc882df9183a0f5b15df9a` | `71b40a90003c260c536f07b35c968f41d0f6daf6` | `docs/evidence/2026-11-28-phase2-verify/README.md`, `docs/evidence/2026-11-28-phase2-verify/environment.txt`, `docs/evidence/2026-11-28-phase2-verify/negative-control/race-and-ill-formed-log.txt`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-all/result.json`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-ca/result.json`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-di/result.json`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-ds/result.json`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-go/result.json`, `docs/evidence/2026-11-28-phase2-verify/runtime-matrix/p2-10-gw/result.json` |
| `ae1e019` | `fb66a3c` | `docs/evidence/2026-11-30-redis-observer/README.md` |
| `ae1e01906ea14fc6ab526b0678de497acd7eacb8` | `fb66a3cc743e6cffe974b0581000ce286077d01c` | `docs/evidence/2026-11-30-redis-observer/README.md`, `docs/java-port/phase2/P2-15.md` |
| `e1ec7f2` | `1fa2a3c` | `java/scripts/tests/test_ws_diff.py` |
| `f916ac4b24227889494b4ea6d7c1f0850e11ffdc` | `b184f092d13d43d7b6064cdf95ab58478229d0c5` | `docs/evidence/2026-11-26-refactor-verify/README.md` |
