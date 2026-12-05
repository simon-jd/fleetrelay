#!/bin/bash
# Debug lab attempts on the private tree (build/fx20/tree). The caller holds the host-wide acceptance lock (<accept.lock>).
B=<repo>/build/fx20; cd $B/tree || exit 9
export PATH="<tools>/bin:<tools>/go/bin:<tools>/maven/bin:/usr/local/bin:/usr/bin:/bin"
echo "$(date -u +%FT%TZ) got lock"
for spec in ${FX20_RUNS:-1: 2:jfr 3:}; do
  n=${spec%%:*}; mode=${spec#*:}; label=fx20-dbg-$n; o=$B/watch/$label; mkdir -p $o
  if [ "$mode" = jfr ]; then FX20_JFR=1 $B/bin/fx20watch.sh frj-$label $o > $o/watch.log 2>&1 & else $B/bin/fx20watch.sh frj-$label $o > $o/watch.log 2>&1 & fi
  w=$!
  echo "$(date -u +%FT%TZ) start $label ($mode)"
  java/scripts/lab-run --label $label --image-set java --build --out build/lab-run/$label --ledger build/fx20-attempts.jsonl > $B/logs-$label.txt 2>&1
  rc=$?
  echo "$(date -u +%FT%TZ) end $label exit $rc verdict $(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('verdict'))" build/lab-run/$label/run.json 2>&1)"
  sleep 2; kill $w 2>/dev/null; pkill -P $w 2>/dev/null; touch $o/stop-dns; wait $w 2>/dev/null
done
echo "$(date -u +%FT%TZ) done"
