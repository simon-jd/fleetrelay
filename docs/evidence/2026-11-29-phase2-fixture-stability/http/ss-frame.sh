#!/bin/bash
set -euo pipefail
export LC_ALL=C
# This header and the socket dump are produced in the same process namespace.
ns=$(readlink /proc/self/ns/net)
printf 'FRAME\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$ns"
"$4" -Htan state time-wait | awk -v stamp="$1/$2/$3/$ns" '
function loopback(h) { return h=="127.0.0.1" || h=="[::1]" || h=="[::ffff:127.0.0.1]" }
{
    if (NF < 4 || $(NF-1) !~ /:[0-9]+$/ || $NF !~ /:[0-9]+$/) { exit 2 }
    a=$(NF-1); b=$NF; p=a; q=b
    sub(/:[^:]+$/, "", a); sub(/:[^:]+$/, "", b)
    if (!loopback(a) || !loopback(b)) next
    sub(/^.*:/, "", p); sub(/^.*:/, "", q)
    ports[p]=1; ports[q]=1; local[p]++; peer[q]++
    if (p==q) both[p]++
}
END {
    lo=1
    for (p=1; p<=65535; p++) {
        if (!(p in ports)) continue
        if (lo<p) printf "ZERO\t%d\t%d\t%s\n", lo, p-1, stamp
        printf "PORT\t%d\t%d\t%d\t%d\t%s\n", p, local[p], peer[p], both[p], stamp
        lo=p+1
    }
    if (lo<=65535) printf "ZERO\t%d\t65535\t%s\n", lo, stamp
    printf "TOTAL\t%d\t%s\n", NR, stamp
}'
