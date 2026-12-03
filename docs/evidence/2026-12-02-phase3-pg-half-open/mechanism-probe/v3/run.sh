#!/bin/bash
# P3-3 design v3 measurement (single observation). Starts frj-p33-probe3-pg with ssl=on (keytool certificate),
# runs TransportCloseProbe, removes the container and the certificate on every exit path.
# JAVA: a JDK 25 java launcher (default: java on PATH). PGJDBC, HIKARI: pgjdbc 42.7.14, HikariCP 7.0.2 and
# slf4j-api (defaults: the local Maven cache).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
JAVA=${JAVA:-java}
PGJDBC=${PGJDBC:-$HOME/.m2/repository/org/postgresql/postgresql/42.7.14/postgresql-42.7.14.jar}
HIKARI=${HIKARI:-$HOME/.m2/repository/com/zaxxer/HikariCP/7.0.2/HikariCP-7.0.2.jar:$HOME/.m2/repository/org/slf4j/slf4j-api/2.0.17/slf4j-api-2.0.17.jar}
CP="$PGJDBC:$HIKARI"
name=frj-p33-probe3-pg
classes=$(mktemp -d "$here/classes.XXXXXX")
certs=$(mktemp -d "$here/certs.XXXXXX")
source "$here/../../docker-resources.sh"
cleanup() { rm -rf "$classes" "$certs"; release_resources; }
trap 'cleanup || exit 1' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"$JAVA" -m jdk.compiler/com.sun.tools.javac.Main -cp "$CP" -d "$classes" "$here/src/TransportCloseProbe.java"
"$JAVA" -cp "$CP:$classes" TransportCloseProbe gen "$certs"
create_container pg --name "$name" -e POSTGRES_PASSWORD=probe -e POSTGRES_USER=probe -e POSTGRES_DB=probe \
  -p 127.0.0.1::5432 postgres:17.6-alpine
pg_id=$(<"$resource_ids/pg.cid")
docker start "$pg_id" >/dev/null
for i in $(seq 1 60); do
  docker exec "$pg_id" pg_isready -U probe -d probe -h 127.0.0.1 >/dev/null 2>&1 && break
  sleep 1
done
sleep 2
docker cp "$certs/server.crt" "$pg_id:/var/lib/postgresql/server.crt"
docker cp "$certs/server.key" "$pg_id:/var/lib/postgresql/server.key"
docker exec -u root "$pg_id" sh -c 'chown postgres:postgres /var/lib/postgresql/server.* && chmod 600 /var/lib/postgresql/server.key'
docker exec "$pg_id" psql -q -U probe -d probe -c "ALTER SYSTEM SET ssl_cert_file='/var/lib/postgresql/server.crt'" \
  -c "ALTER SYSTEM SET ssl_key_file='/var/lib/postgresql/server.key'" -c "ALTER SYSTEM SET ssl=on" \
  -c "SELECT pg_reload_conf()" >/dev/null
sleep 1
port=$(docker port "$pg_id" 5432/tcp | head -n 1 | sed 's/.*://')
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) image postgres:17.6-alpine $(docker image inspect postgres:17.6-alpine --format '{{.Id}}'), ssl=$(docker exec "$pg_id" psql -tA -U probe -d probe -c 'SHOW ssl')"
echo "# $(sysctl -n net.ipv4.tcp_wmem | tr '\t' ' ' | sed 's/^/tcp_wmem /'); $(sysctl -n net.ipv4.tcp_rmem | tr '\t' ' ' | sed 's/^/tcp_rmem /')"
"$JAVA" -cp "$CP:$classes" TransportCloseProbe run 127.0.0.1 "$port" probe probe probe
echo "# $(date -u +%Y-%m-%dT%H:%M:%SZ) done"
