#!/usr/bin/env bash
# Run both modes in counterbalanced order, retaining all outcomes including baseline failures.
set -eu
pair=${1:?pass a pair number from 1 to 6}
case "$pair" in
  1|3|5) order=(A B) ;;
  2|4|6) order=(B A) ;;
  *) exit 2 ;;
esac
cd "$(dirname "$0")/../.."
baseline=af0c2bc2a5e62e0ddc203b9f867b6b7f5769346f
candidate=b3db71445fd9ecb6cc1075699de0ca70808c0ac1
phases=(--rounds 200 --warmup 8 --cooldown 4)
case "${2:-}" in
  "") ;;
  --reorder) phases=(--rounds 16 --warmup 2 --cooldown 2 --reorder) ;;
  *) exit 2 ;;
esac
failed=0
for mode in default platform; do
  for arm in "${order[@]}"; do
    revision=$baseline
    if [[ "$arm" = B ]]; then revision=$candidate; fi
    echo "JDBC_ARM $pair $mode $arm"
    status=0
    python3 scripts/jdbc-cold/replay.py "$revision" "$mode" "${phases[@]}" || status=$?
    echo "JDBC_STATUS $status"
    if ((status)); then failed=1; fi
  done
  order=("${order[1]}" "${order[0]}")
done
exit "$failed"
