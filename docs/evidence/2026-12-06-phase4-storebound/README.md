# P4-7 evidence: control-api request throughput with and without StoreBound (Java only)

Written by `check.py --render` from the raw files of this directory; `python3 -B check.py` recomputes every figure and fails when this file, results.json or the inventory row differ.

## Results

| Setting | K | median A (before) | median B (after) | pair ratios B/A | A/A spread | verdict |
|---|---|---|---|---|---|---|
| on 1 CPU, the lab limit | 8 | 2,414 | 2,431 | 0.994-1.016 | 3.7 % | within noise |
| on 2 CPUs | 16 | 2,553 | 2,507 | 0.936-1.020 | 5.3 % | within noise |

check.py recorded when design.json was written: `1470ed6d3f03`; this directory's check.py is the same file.

D-30 cost sentence:

> Cost of the bound (P4-7, Java only: control-api with StoreBound on every store route, at P4-6's base, against P4-6, where only GET /v1/devices and POST /v1/commands keep it, so the cost is that of the routes P4-6 unwrapped; full PostgreSQL store, P4-3's REST throughput mode with 8 clients on 1 CPU and 16 on 2 CPUs, each submitting a command and reading it back; median of five AB/BA pairs per setting; docs/evidence/2026-12-06-phase4-storebound): on 1 CPU, the lab limit, within noise: a difference below the A/A spread of 3.7 % cannot be resolved by this method (2,414 against 2,431 requests/s with and without, pair ratios 0.994-1.016, A/A spread 3.7 %); on 2 CPUs, within noise: a difference below the A/A spread of 5.3 % cannot be resolved by this method (2,553 against 2,507 requests/s with and without, pair ratios 0.936-1.020, A/A spread 5.3 %). The phase-2 figures (memory mode, 64 keep-alive loops, P2-3.md:123: about 14-20 % on 1 CPU, about 8 % on 2 CPUs) were taken with another method and are not directly comparable.

## Attempts

| group | pair | try | labels | status | cause |
|---|---|---|---|---|---|
| aa aa-c1 | 0 | 1 | p4-7-cal-aa-c1-t1-p0-a, p4-7-cal-aa-c1-t1-p0-b | used | - |
| aa aa-c1 | 1 | 1 | p4-7-cal-aa-c1-t1-p1-a, p4-7-cal-aa-c1-t1-p1-b | used | - |
| aa aa-c1 | 2 | 1 | p4-7-cal-aa-c1-t1-p2-a, p4-7-cal-aa-c1-t1-p2-b | used | - |
| aa aa-c2 | 0 | 1 | p4-7-cal-aa-c2-t1-p0-a, p4-7-cal-aa-c2-t1-p0-b | used | - |
| aa aa-c2 | 1 | 1 | p4-7-cal-aa-c2-t1-p1-a, p4-7-cal-aa-c2-t1-p1-b | used | - |
| aa aa-c2 | 2 | 1 | p4-7-cal-aa-c2-t1-p2-a, p4-7-cal-aa-c2-t1-p2-b | used | - |
| sweep sw-c1-k16 | 0 | 1 | p4-7-cal-sw-c1-k16-t1-p0-a, p4-7-cal-sw-c1-k16-t1-p0-b | used | - |
| sweep sw-c1-k32 | 0 | 1 | p4-7-cal-sw-c1-k32-t1-p0-a, p4-7-cal-sw-c1-k32-t1-p0-b | used | - |
| sweep sw-c1-k64 | 0 | 1 | p4-7-cal-sw-c1-k64-t1-p0-a, p4-7-cal-sw-c1-k64-t1-p0-b | used | - |
| sweep sw-c1-k8 | 0 | 1 | p4-7-cal-sw-c1-k8-t1-p0-a, p4-7-cal-sw-c1-k8-t1-p0-b | used | - |
| sweep sw-c2-k128 | 0 | 1 | p4-7-cal-sw-c2-k128-t1-p0-a, p4-7-cal-sw-c2-k128-t1-p0-b | used | - |
| sweep sw-c2-k16 | 0 | 1 | p4-7-cal-sw-c2-k16-t1-p0-a, p4-7-cal-sw-c2-k16-t1-p0-b | used | - |
| sweep sw-c2-k32 | 0 | 1 | p4-7-cal-sw-c2-k32-t1-p0-a, p4-7-cal-sw-c2-k32-t1-p0-b | used | - |
| sweep sw-c2-k64 | 0 | 1 | p4-7-cal-sw-c2-k64-t1-p0-a, p4-7-cal-sw-c2-k64-t1-p0-b | used | - |
| counted c1 | 0 | 1 | p4-7-c1-t1-p0-a, p4-7-c1-t1-p0-b | used | - |
| counted c1 | 1 | 1 | p4-7-c1-t1-p1-a, p4-7-c1-t1-p1-b | used | - |
| counted c1 | 2 | 1 | p4-7-c1-t1-p2-a, p4-7-c1-t1-p2-b | used | - |
| counted c1 | 3 | 1 | p4-7-c1-t1-p3-a, p4-7-c1-t1-p3-b | used | - |
| counted c1 | 4 | 1 | p4-7-c1-t1-p4-a, p4-7-c1-t1-p4-b | used | - |
| counted c2 | 0 | 1 | p4-7-c2-t1-p0-a, p4-7-c2-t1-p0-b | used | - |
| counted c2 | 1 | 1 | p4-7-c2-t1-p1-a, p4-7-c2-t1-p1-b | used | - |
| counted c2 | 2 | 1 | p4-7-c2-t1-p2-a, p4-7-c2-t1-p2-b | used | - |
| counted c2 | 3 | 1 | p4-7-c2-t1-p3-a, p4-7-c2-t1-p3-b | used | - |
| counted c2 | 4 | 1 | p4-7-c2-t1-p4-a, p4-7-c2-t1-p4-b | used | - |

## Runs

Second/first is the second half's steady requests/s over the first half's (descriptive, part of no rule: the acknowledgement backlog of the REST mode grows through a run, so the method pulls the difference between the variants towards zero; design.json method_limits).

| run | steady req/s | first half | second half | second/first | reads (steady) | errors | control-api CPU share | valid |
|---|---|---|---|---|---|---|---|---|
| p4-7-c1-t1-p0-a | 2,414 | 2,538 | 2,288 | 0.901 | 289,725 | 0 | 0.68 | yes |
| p4-7-c1-t1-p0-b | 2,438 | 2,567 | 2,304 | 0.897 | 292,529 | 0 | 0.67 | yes |
| p4-7-c1-t1-p1-a | 2,410 | 2,555 | 2,260 | 0.885 | 289,232 | 0 | 0.67 | yes |
| p4-7-c1-t1-p1-b | 2,424 | 2,569 | 2,274 | 0.885 | 290,865 | 0 | 0.67 | yes |
| p4-7-c1-t1-p2-a | 2,395 | 2,517 | 2,266 | 0.900 | 287,365 | 0 | 0.68 | yes |
| p4-7-c1-t1-p2-b | 2,391 | 2,578 | 2,197 | 0.852 | 286,896 | 0 | 0.68 | yes |
| p4-7-c1-t1-p3-a | 2,445 | 2,541 | 2,346 | 0.923 | 293,368 | 0 | 0.68 | yes |
| p4-7-c1-t1-p3-b | 2,431 | 2,567 | 2,288 | 0.891 | 291,735 | 0 | 0.68 | yes |
| p4-7-c1-t1-p4-a | 2,420 | 2,574 | 2,263 | 0.879 | 290,467 | 0 | 0.68 | yes |
| p4-7-c1-t1-p4-b | 2,460 | 2,569 | 2,346 | 0.913 | 295,173 | 0 | 0.68 | yes |
| p4-7-c2-t1-p0-a | 2,450 | 2,574 | 2,323 | 0.902 | 293,982 | 0 | 0.48 | yes |
| p4-7-c2-t1-p0-b | 2,498 | 2,774 | 2,213 | 0.798 | 299,838 | 0 | 0.47 | yes |
| p4-7-c2-t1-p1-a | 2,500 | 2,750 | 2,242 | 0.815 | 300,055 | 0 | 0.48 | yes |
| p4-7-c2-t1-p1-b | 2,340 | 2,746 | 1,918 | 0.698 | 280,810 | 0 | 0.46 | yes |
| p4-7-c2-t1-p2-a | 2,553 | 2,763 | 2,336 | 0.845 | 306,375 | 0 | 0.47 | yes |
| p4-7-c2-t1-p2-b | 2,541 | 2,737 | 2,337 | 0.854 | 304,945 | 0 | 0.48 | yes |
| p4-7-c2-t1-p3-a | 2,613 | 2,771 | 2,450 | 0.884 | 313,610 | 0 | 0.50 | yes |
| p4-7-c2-t1-p3-b | 2,570 | 2,757 | 2,375 | 0.862 | 308,376 | 0 | 0.48 | yes |
| p4-7-c2-t1-p4-a | 2,561 | 2,768 | 2,350 | 0.849 | 307,407 | 0 | 0.48 | yes |
| p4-7-c2-t1-p4-b | 2,507 | 2,650 | 2,359 | 0.890 | 300,813 | 0 | 0.48 | yes |
| p4-7-cal-aa-c1-t1-p0-a | 2,516 | 2,547 | 2,483 | 0.975 | 301,921 | 0 | 0.70 | yes |
| p4-7-cal-aa-c1-t1-p0-b | 2,473 | 2,445 | 2,503 | 1.023 | 296,780 | 0 | 0.70 | yes |
| p4-7-cal-aa-c1-t1-p1-a | 2,464 | 2,552 | 2,372 | 0.929 | 295,754 | 0 | 0.68 | yes |
| p4-7-cal-aa-c1-t1-p1-b | 2,374 | 2,569 | 2,173 | 0.846 | 284,887 | 0 | 0.67 | yes |
| p4-7-cal-aa-c1-t1-p2-a | 2,388 | 2,575 | 2,195 | 0.852 | 286,619 | 0 | 0.67 | yes |
| p4-7-cal-aa-c1-t1-p2-b | 2,361 | 2,584 | 2,128 | 0.824 | 283,308 | 0 | 0.67 | yes |
| p4-7-cal-aa-c2-t1-p0-a | 2,523 | 2,750 | 2,288 | 0.832 | 302,796 | 0 | 0.46 | yes |
| p4-7-cal-aa-c2-t1-p0-b | 2,554 | 2,750 | 2,351 | 0.855 | 306,479 | 0 | 0.49 | yes |
| p4-7-cal-aa-c2-t1-p1-a | 2,572 | 2,758 | 2,381 | 0.863 | 308,650 | 0 | 0.48 | yes |
| p4-7-cal-aa-c2-t1-p1-b | 2,497 | 2,732 | 2,254 | 0.825 | 299,715 | 0 | 0.47 | yes |
| p4-7-cal-aa-c2-t1-p2-a | 2,512 | 2,740 | 2,279 | 0.832 | 301,466 | 0 | 0.46 | yes |
| p4-7-cal-aa-c2-t1-p2-b | 2,380 | 2,758 | 1,988 | 0.721 | 285,626 | 0 | 0.44 | yes |
| p4-7-cal-sw-c1-k16-t1-p0-a | 2,650 | 2,666 | 2,631 | 0.987 | 159,000 | 0 | 0.72 | yes |
| p4-7-cal-sw-c1-k16-t1-p0-b | 2,553 | 2,536 | 2,572 | 1.014 | 153,171 | 0 | 0.72 | yes |
| p4-7-cal-sw-c1-k32-t1-p0-a | 2,564 | 2,576 | 2,551 | 0.990 | 153,873 | 0 | 0.70 | yes |
| p4-7-cal-sw-c1-k32-t1-p0-b | 2,584 | 2,600 | 2,569 | 0.988 | 155,069 | 0 | 0.71 | yes |
| p4-7-cal-sw-c1-k64-t1-p0-a | 2,572 | 2,570 | 2,571 | 1.000 | 154,337 | 0 | 0.72 | yes |
| p4-7-cal-sw-c1-k64-t1-p0-b | 2,554 | 2,543 | 2,569 | 1.010 | 153,280 | 0 | 0.73 | yes |
| p4-7-cal-sw-c1-k8-t1-p0-a | 2,585 | 2,590 | 2,581 | 0.997 | 155,129 | 0 | 0.71 | yes |
| p4-7-cal-sw-c1-k8-t1-p0-b | 2,528 | 2,514 | 2,561 | 1.019 | 151,686 | 0 | 0.69 | yes |
| p4-7-cal-sw-c2-k128-t1-p0-a | 2,671 | 2,647 | 2,695 | 1.018 | 160,481 | 0 | 0.51 | yes |
| p4-7-cal-sw-c2-k128-t1-p0-b | 2,672 | 2,634 | 2,711 | 1.029 | 160,350 | 0 | 0.51 | yes |
| p4-7-cal-sw-c2-k16-t1-p0-a | 2,716 | 2,707 | 2,725 | 1.007 | 162,987 | 0 | 0.50 | yes |
| p4-7-cal-sw-c2-k16-t1-p0-b | 2,715 | 2,755 | 2,671 | 0.970 | 162,902 | 0 | 0.50 | yes |
| p4-7-cal-sw-c2-k32-t1-p0-a | 2,683 | 2,676 | 2,688 | 1.005 | 161,000 | 0 | 0.51 | yes |
| p4-7-cal-sw-c2-k32-t1-p0-b | 2,709 | 2,735 | 2,688 | 0.983 | 162,572 | 0 | 0.50 | yes |
| p4-7-cal-sw-c2-k64-t1-p0-a | 2,714 | 2,689 | 2,740 | 1.019 | 162,892 | 0 | 0.51 | yes |
| p4-7-cal-sw-c2-k64-t1-p0-b | 2,678 | 2,641 | 2,713 | 1.027 | 160,719 | 0 | 0.50 | yes |
