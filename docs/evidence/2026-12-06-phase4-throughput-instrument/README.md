# P4-17 throughput-instrument self-test

Not a result: two short REST runs per cell show that the runner's Java-against-Java and A/A pairs run each half on its own variant's images.json, record its repository-relative path, and that the load generator counts failed reads. `check.py` recomputes everything below from the raw files.

- control-api images: c0 `a41e03e4f30e`, c1 `280a7452a6b0` (images/provenance.json)
- prereg.json SHA-256 `ec0a82573d6999dd6db654d1e5dc7c484b71b592bf13b7dc1d491d7d6ed27fd8`; aa-prereg.json SHA-256 `155f35c14a9bb2d53f8af7bc7c9fb9bad3d25a411d93ca619f594ac099c32cc2`

| run | cell | kind | variant | images | control-api image | cpuset | cpu.max | requests/s | read errors | errors |
|---|---|---|---|---|---|---|---|---|---|---|
| p4-17-r1-aa-p0-a | aa | aa | A | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c0.json` | `sha256:9e8f8c47827e` | 0-1 | 100000 100000 | 1091.4 | 0 | none |
| p4-17-r1-aa-p0-b | aa | aa | B | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c0.json` | `sha256:9e8f8c47827e` | 0-1 | 100000 100000 | 1055.1 | 0 | none |
| p4-17-r1-c1-p0-a | c1 | java-only | A | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c0.json` | `sha256:9e8f8c47827e` | 0-1 | 100000 100000 | 1080.1 | 0 | none |
| p4-17-r1-c1-p0-b | c1 | java-only | B | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c1.json` | `sha256:a5a13f75bc5b` | 0-1 | 100000 100000 | 1117.7 | 0 | none |
| p4-17-r1-c2-p0-a | c2 | java-only | A | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c0.json` | `sha256:9e8f8c47827e` | 0-1,14-15 | 200000 100000 | 1327.9 | 0 | none |
| p4-17-r1-c2-p0-b | c2 | java-only | B | `docs/evidence/2026-12-06-phase4-throughput-instrument/images/images-c1.json` | `sha256:a5a13f75bc5b` | 0-1,14-15 | 200000 100000 | 1327.8 | 0 | none |
