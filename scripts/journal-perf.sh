#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root. Rebuild both sides with the same workload.
before=3daf1f8c1cff48509d8a5c8bdd52bdf75ffec720
after=$(git rev-parse "${1:-HEAD}^{commit}")
out=${2:-journal-measurements}
mkdir "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export GOMAXPROCS=6
run() {
  local rev=$1
  "$work/$rev/run" -test.v -test.run '^TestJournalWorkload$' | sed -n 's/^JOURNAL //p'
}
for rev in "$before" "$after"; do
  source_dir="$work/$rev"
  mkdir "$source_dir"
  git archive "$rev" go.mod go.sum gen cmd/device-sim | tar -xf - -C "$source_dir"
  cp cmd/device-sim/journal_perf_test.go "$source_dir/cmd/device-sim"
  (cd "$source_dir"; go test -c -trimpath -o run ./cmd/device-sim)
  FLEET_BENCH_REV="$rev" FLEET_BENCH_PROFILE="$out/$rev.cpu" run "$rev" >>"$out/profiles.jsonl"
  go tool pprof -top -cum -nodecount=40 "$source_dir/run" "$out/$rev.cpu" > "$out/$rev.cpu.txt"
  go tool pprof -top -alloc_space -nodecount=40 "$source_dir/run" "$out/$rev.cpu.alloc" > "$out/$rev.alloc.txt"
done
for pair in {1..6}; do
  revisions=("$before" "$after")
  if ((pair % 2 == 0)); then revisions=("$after" "$before"); fi
  for rev in "${revisions[@]}";do
    FLEET_BENCH_REV="$rev" run "$rev" >>"$out/runs.jsonl"
  done
done
python3 - "$out/runs.jsonl" <<'PY'
import json,sys,statistics
runs=list(map(json.loads,open(sys.argv[1])))
assert len(runs)==12 and len({r['snapshot_sha256'] for r in runs})==1
for rev in dict.fromkeys(r['sha'] for r in runs):
    side=[r for r in runs if r['sha']==rev]
    assert len(side)==6 and all(r['fresh']==1536 and r['replays']==384 and not r['profile'] for r in side)
    print(rev, 'median fresh ACKs/s', statistics.median(r["fresh_per_s"] for r in side))
PY
