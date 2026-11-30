#!/usr/bin/env bash
set -euo pipefail
proc="/proc/$1"
readlink "$proc/ns/net"
awk '{print $22}' "$proc/stat"
readlink "$proc/exe"
tr '\0' '\n' < "$proc/cmdline"
/fixture-ss -H -ltnp "sport = :$2"
awk '{print $22}' "$proc/stat"
