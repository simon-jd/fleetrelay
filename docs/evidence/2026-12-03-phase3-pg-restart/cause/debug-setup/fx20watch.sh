#!/bin/bash
# Debug watcher for one lab attempt (compose project $1), output dir $2. Starts JFR in control-api once it runs,
# probes DNS from control-api while PostgreSQL is down, and after PostgreSQL's restart takes JSON thread dumps
# (sidecar jcmd, outside the container's cgroup), pg_stat_activity and JFR dumps.
p=$1; o=$2; mkdir -p $o; JDK=eclipse-temurin:25-jdk
ts() { date -u +%H:%M:%S.%3N; }
cid() { docker ps -q --filter "label=com.docker.compose.project=$p" --filter "label=com.docker.compose.service=$1" | head -1; }
jc() { docker run --rm --name frj-fx20-jcmd-$RANDOM --pid=container:$CA --user 100:101 --cap-drop ALL $JDK jcmd $JP "$@"; }
for i in $(seq 1 3000); do CA=$(cid control-api); [ -n "$CA" ] && break; sleep 0.2; done
[ -z "$CA" ] && { echo "$(ts) no control-api"; exit 1; }
for i in $(seq 1 100); do JP=$(docker run --rm --pid=container:$CA --user 100:101 --cap-drop ALL $JDK jcmd -l 2>/dev/null | awk '/app.jar/{print $1}'); [ -n "$JP" ] && break; sleep 0.5; done
echo "$(ts) control-api $CA java pid $JP"
if [ -n "$FX20_JFR" ]; then
  jc JFR.start name=fx20 settings=default jdk.JavaExceptionThrow#enabled=true jdk.ThreadPark#threshold=20ms jdk.SocketRead#threshold=20ms jdk.SocketWrite#threshold=20ms jdk.VirtualThreadPinned#threshold=0ms jdk.VirtualThreadSubmitFailed#enabled=true > $o/jfr-start.txt 2>&1
  echo "$(ts) jfr started rc=$?"
fi
PG=""
for i in $(seq 1 6000); do PG=$(cid postgres); [ -n "$PG" ] && break; sleep 0.2; done
echo "$(ts) postgres $PG"
# wait for the kill: container stops running
while [ "$(docker inspect -f '{{.State.Running}}' $PG 2>/dev/null)" = true ]; do sleep 0.05; done
echo "$(ts) postgres not running"
# DNS probe loop in background until stopped
( while [ ! -f $o/stop-dns ]; do a=$(ts); r=$(timeout 6 docker exec $CA getent hosts postgres 2>&1; echo "rc=$?"); echo "$a -> $(ts) $(echo $r | tr '\n' ' ')"; sleep 0.15; done ) > $o/dns-probe.txt 2>&1 &
# TCP sockets of control-api to port 5432 (hex 1538): state 01 ESTABLISHED, 02 SYN_SENT; with timer fields
( while [ ! -f $o/stop-dns ]; do echo "== $(ts)"; timeout 3 docker exec $CA cat /proc/net/tcp 2>&1 | awk '$3 ~ /:1538$/ {print $2, $3, $4, $6, $7}'; sleep 0.1; done ) > $o/tcp-probe.txt 2>&1 &
# wait for the 3rd "ready to accept connections"
for i in $(seq 1 600); do n=$(docker logs $PG 2>&1 | grep -c 'ready to accept connections'); [ "$n" -ge 3 ] && break; sleep 0.1; done
T0=$(ts); echo "$T0 postgres ready (count $n)"
dump() { local n=$1; local a=$(ts); jc Thread.dump_to_file -format=json /tmp/td$n.json > $o/td$n.jcmd.txt 2>&1; docker exec $CA cat /tmp/td$n.json > $o/td$n.json 2>/dev/null; docker exec $CA rm -f /tmp/td$n.json; echo "$a dump $n -> $(ts) bytes $(wc -c < $o/td$n.json)"; }
sleep 0.6; dump 1
sleep 0.5; dump 2
sleep 0.5; dump 3
a=$(ts); docker exec $PG psql -X -U fleetrelay -d fleetrelay -At -c "SELECT now(), pid, state, backend_start, client_addr, application_name, wait_event_type, wait_event, left(query,80) FROM pg_stat_activity WHERE datname='fleetrelay'" > $o/pg_stat_activity-1.txt 2>&1; echo "$a pg_stat_activity"
[ -n "$FX20_JFR" ] && { a=$(ts); jc JFR.dump name=fx20 filename=/tmp/fx20-1.jfr > $o/jfr-dump1.txt 2>&1; docker exec $CA cat /tmp/fx20-1.jfr > $o/fx20-1.jfr; docker exec $CA rm -f /tmp/fx20-1.jfr; echo "$a jfr dump1 -> $(ts) $(wc -c < $o/fx20-1.jfr)"; }
sleep 2; dump 4
sleep 4; dump 5
touch $o/stop-dns; wait
echo "$(ts) done"
