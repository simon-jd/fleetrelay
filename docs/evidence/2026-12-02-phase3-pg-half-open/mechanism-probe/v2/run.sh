#!/bin/bash
# P3-3 design v2 measurement (single observation). Starts frj-p33-probe2-pg, runs WriteBoundProbe, removes it.
# JAVA: a JDK 25 java launcher (default: java on PATH). PGJDBC: the pgjdbc 42.7.14 jar (default: the local Maven cache).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
JAVA=${JAVA:-java}
PGJDBC=${PGJDBC:-$HOME/.m2/repository/org/postgresql/postgresql/42.7.14/postgresql-42.7.14.jar}
name=frj-p33-probe2-pg
source "$here/../../docker-resources.sh"
cleanup() { release_resources; }
trap 'cleanup || exit 1' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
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
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) image postgres:17.6-alpine $(docker image inspect postgres:17.6-alpine --format '{{.Id}}')"
echo "# $(sysctl -n net.ipv4.tcp_wmem | tr '\t' ' ' | sed 's/^/tcp_wmem /'); $(sysctl -n net.ipv4.tcp_rmem | tr '\t' ' ' | sed 's/^/tcp_rmem /')"
"$JAVA" -cp "$PGJDBC" "$here/src/WriteBoundProbe.java" 127.0.0.1 "$port" probe probe probe
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) done"
