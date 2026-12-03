#!/bin/bash
# P3-3 design measurement (single observation). Starts frj-p33-probe-pg, runs HalfOpenProbe, removes the container.
# JDK: a JDK 25 home (default: the JDK of the java on PATH). Copied into the evidence with the JDK path taken from the
# environment. Each invocation removes its own container and anonymous volume.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
JDK=${JDK:-$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")}
JAR=$HOME/.m2/repository/org/postgresql/postgresql/42.7.14/postgresql-42.7.14.jar
name=frj-p33-probe-pg
source "$here/../../docker-resources.sh"
classes=$(mktemp -d)
cleanup() {
  if [[ -s "$resource_ids/pg.cid" ]]; then
    docker unpause "$(<"$resource_ids/pg.cid")" >/dev/null 2>&1 || true
  fi
  rm -r "$classes"
  release_resources
}
trap 'cleanup || exit 1' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"$JDK/bin/javac" -d "$classes" -cp "$JAR" "$here"/src/probe/*.java
create_container pg --name "$name" -e POSTGRES_PASSWORD=probe -e POSTGRES_USER=probe -e POSTGRES_DB=probe \
  -p 127.0.0.1::5432 postgres:17.6-alpine
pg_id=$(<"$resource_ids/pg.cid")
docker start "$pg_id" >/dev/null
port=$(docker port "$pg_id" 5432/tcp | head -n 1 | sed 's/.*://')
for i in $(seq 1 60); do
  docker exec "$pg_id" pg_isready -U probe -d probe -h 127.0.0.1 >/dev/null 2>&1 && break
  sleep 1
done
sleep 1
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) image postgres:17.6-alpine $(docker image inspect postgres:17.6-alpine --format '{{.Id}}'), docker userland proxy on"
"$JDK/bin/java" -cp "$classes:$JAR" probe.HalfOpenProbe 127.0.0.1 "$port" probe probe probe "$pg_id"
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) done"
