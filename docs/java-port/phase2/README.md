# Phase 2 harness

Shared files for the phase live here and under `java/scripts`, `java/fleetrelay-runtime`, `java/fleetrelay-relay`, and `java/fleetrelay-test-support`. Later packages use them and do not edit them.

## Package documents

Each package writes `docs/java-port/phase2/<id>.md` after its commands have run on this machine. The document records the git SHA (`git rev-parse HEAD`), the machine, the Go, Java, Python, and Docker versions, every command with its exit code, and a short excerpt of the output. It names any transaction, concurrency, network-failure, recovery, data-consistency, or protocol-compatibility behaviour the package touched.

## Commands

Run these from the repository root. `java/scripts/mvn` is the Maven entry point.

| Command | What it checks |
|---|---|
| `java/scripts/go-bin [--out DIR]` | `go build -o DIR/ ./cmd/... ./tests/e2e/wsprobe` (default `build/go-bin`) and records `go version` |
| `java/scripts/java-bin [--out DIR]` | Launchers for control-api, dispatcher, stream-gateway, device-sim, and wsprobe |
| `java/scripts/runtime-matrix --java LIST --label L` | `TestRealServicesDeliverCommandToSimulator` against a mix of `build/go-bin` and Java launchers |
| `java/scripts/frstack up\|down --label L [--java LIST] [--services LIST]` | Host-process stack plus migrated PostgreSQL and Redis. Importable as a Python module |
| `java/scripts/require-tests MODULE CLASS...` | A surefire or failsafe report with tests > 0 and no failures, errors, or skips |
| `java/scripts/jcstress-check REGEX [--mode M]` | The runnable jcstress jar (default mode `quick`) |
| `java/scripts/check-go-goldens` | Manifested `go-fixtures/*gen.go.txt` outputs, then `check-goldens` and `check-config-goldens` |
| `java/scripts/service-image-check SERVICE [--go] [--label L]` | Lab image: user, read-only root, `/readyz`, healthcheck, `/metrics` bytes |
| `java/scripts/image-check IMAGE [--http-port N] [--label L]` | Java image gc, epoll, and `/readyz` checks |

`--java` is `none`, `all`, or a comma list of `control-api`, `dispatcher`, `stream-gateway`, `device-sim`.

## Labels, names, and ports

A label matches `[a-z0-9][a-z0-9-]{0,62}`. Containers and networks are `frj-<label>` or `frj-<label>-*` and are removed on every exit path, including setup failures. Two labels can run at once when neither name is a prefix of the other (`p2-1-go` does not match `p2-1-stack`). Cleanup for `p2-3` also removes everything of a concurrently running `p2-3-java`, so start every label with your package id and give side-by-side stacks sibling labels (`p2-3-go` and `p2-3-java`, never `p2-3` and `p2-3-java`). SIGTERM and SIGHUP stop `runtime-matrix`, `frstack` and `service-image-check` through the same cleanup path. Only SIGKILL skips it, and the next run with the same label removes the leftovers first. Host binds use `127.0.0.1` and an ephemeral port. They do not use 8080, 8081, 8082, 8083, 9090, or 3001. Inside a container the service keeps its own port and publishes it as `127.0.0.1::port`.

Exit codes, unless a script documents otherwise: 0 the checked thing passed, 1 it failed, 2 the harness or Docker or the build failed. A Java launcher whose boot jar is missing exits 127. `runtime-matrix` treats that as a test failure (exit 1), not a setup error.

## One executable jar

A service module produces exactly one Spring Boot executable jar, from one `spring-boot:repackage` execution. A second execution runs the goal twice. Maven's default file name is `java/<service>/target/<service>-<version>.jar`. This reactor sets `finalName` to the artifact id, so the file is `java/<service>/target/<service>.jar`. `deploy/docker/java-service.Dockerfile` copies the single `*.jar` in that directory, so either name works. `*.jar.original` is not part of the copy.

## Go fixtures

A generator is `java/<module>/src/test/resources/go-fixtures/<name>gen.go.txt` with a sibling `<name>gen.files` listing one output file name per line. `check-go-goldens` copies the generator to `build/_<name>gen/main.go` and runs `go run . <tmpdir>` inside this module.
