# Closed-loop instrument self-test

Prefix: p4-2-r6-
Plan: frozen, then A/A, then Go/Java.

These are instrument checks from a non-exclusive window. The noise is Go only. They are not results.

## Attempts

| label | kind | start | verdict | cause |
| --- | --- | --- | --- | --- |
| p4-2-r6-frozen | frozen | 2026-12-05T09:30:10.170102Z | passed | - |
| p4-2-r6-aa | aa | 2026-12-05T09:32:40.688948Z | completed | - |
| p4-2-r6-aa-p0-a | aa | 2026-12-05T09:32:40.688948Z | passed | - |
| p4-2-r6-aa-p0-b | aa | 2026-12-05T09:35:11.077611Z | passed | - |
| p4-2-r6-aa-p1-b | aa | 2026-12-05T09:41:49.673988Z | passed | - |
| p4-2-r6-aa-p1-a | aa | 2026-12-05T09:44:20.941175Z | passed | - |
| p4-2-r6-aa-p2-a | aa | 2026-12-05T09:46:51.084295Z | passed | - |
| p4-2-r6-aa-p2-b | aa | 2026-12-05T09:49:21.278628Z | passed | - |
| p4-2-r6-aa-p3-b | aa | 2026-12-05T09:51:51.471480Z | passed | - |
| p4-2-r6-aa-p3-a | aa | 2026-12-05T09:54:22.297551Z | passed | - |
| p4-2-r6-aa-p4-a | aa | 2026-12-05T09:56:52.671482Z | passed | - |
| p4-2-r6-aa-p4-b | aa | 2026-12-05T09:59:22.819267Z | passed | - |
| p4-2-r6-gj | go-vs-java | 2026-12-05T10:01:52.990567Z | completed | - |
| p4-2-r6-gj-p0-go | go-vs-java | 2026-12-05T10:01:52.990567Z | passed | - |
| p4-2-r6-gj-p0-java | go-vs-java | 2026-12-05T10:04:23.202642Z | passed | - |

## A/A noise

per-pair differences: 0.01702204765751958, 0.03796019405126572, 0.0005814149044454098, -0.0005465568974614143, -0.01820332882925868
range: 0.0561635228805244
maximum absolute difference: 0.03796019405126572

## Differential

median_frozen: 0.26464746589772403
median_instrument: 0.2859005709178746
absolute gap: 0.021253105020150542
verdict: pass

## Go/Java

side go client_submit_to_succeeded_s p50 0.25341605860739946 p95 0.2749702329747379 p99 0.3179990742355585
side go created_to_succeeded_us p50 237187 p95 251690 p99 302709
side go failures 0 timeouts 0
side java client_submit_to_succeeded_s p50 0.2535831108689308 p95 0.2771809520199895 p99 0.27858723793178797
side java created_to_succeeded_us p50 236438 p95 261867 p99 271707
side java failures 0 timeouts 0

## Resources

run p4-2-r6-aa-p0-a
service control-api cpu_seconds 0.463337 rss_kib_peak 17096 rss_kib_mean 16711.333333333332
service device-1 cpu_seconds 0.044717 rss_kib_peak 16212 rss_kib_mean 16111.333333333334
service device-2 cpu_seconds 0.044569 rss_kib_peak 16108 rss_kib_mean 16106.666666666666
service device-3 cpu_seconds 0.045116 rss_kib_peak 16140 rss_kib_mean 16140.0
service device-4 cpu_seconds 0.043889 rss_kib_peak 16208 rss_kib_mean 16204.0
service dispatcher cpu_seconds 0.220879 rss_kib_peak 16852 rss_kib_mean 16811.333333333332
service gateway-a cpu_seconds 0.200359 rss_kib_peak 20620 rss_kib_mean 20620.0
service gateway-b cpu_seconds 0.078382 rss_kib_peak 15004 rss_kib_mean 14988.0
service postgres cpu_seconds 0.920168 rss_kib_peak 27272 rss_kib_mean 27272.0
service redis cpu_seconds 0.203764 rss_kib_peak 24200 rss_kib_mean 24140.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p0-b
service control-api cpu_seconds 0.313818 rss_kib_peak 16784 rss_kib_mean 16696.0
service device-1 cpu_seconds 0.02238 rss_kib_peak 16168 rss_kib_mean 16166.666666666666
service device-2 cpu_seconds 0.02313 rss_kib_peak 16228 rss_kib_mean 16078.0
service device-3 cpu_seconds 0.022513 rss_kib_peak 16356 rss_kib_mean 16199.333333333334
service device-4 cpu_seconds 0.022317 rss_kib_peak 16096 rss_kib_mean 16095.333333333334
service dispatcher cpu_seconds 0.154754 rss_kib_peak 16924 rss_kib_mean 16924.0
service gateway-a cpu_seconds 0.140836 rss_kib_peak 20912 rss_kib_mean 20649.333333333332
service gateway-b cpu_seconds 0.072427 rss_kib_peak 15036 rss_kib_mean 15012.0
service postgres cpu_seconds 0.665846 rss_kib_peak 27196 rss_kib_mean 27196.0
service redis cpu_seconds 0.156919 rss_kib_peak 24348 rss_kib_mean 24293.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p1-a
service control-api cpu_seconds 0.305286 rss_kib_peak 16836 rss_kib_mean 16748.0
service device-1 cpu_seconds 0.022874 rss_kib_peak 16228 rss_kib_mean 16226.666666666666
service device-2 cpu_seconds 0.023046 rss_kib_peak 16312 rss_kib_mean 16048.0
service device-3 cpu_seconds 0.02251 rss_kib_peak 16088 rss_kib_mean 16086.666666666666
service device-4 cpu_seconds 0.023518 rss_kib_peak 16228 rss_kib_mean 16228.0
service dispatcher cpu_seconds 0.146528 rss_kib_peak 16792 rss_kib_mean 16633.333333333332
service gateway-a cpu_seconds 0.142529 rss_kib_peak 20864 rss_kib_mean 20574.0
service gateway-b cpu_seconds 0.071864 rss_kib_peak 15132 rss_kib_mean 15120.0
service postgres cpu_seconds 0.632834 rss_kib_peak 27324 rss_kib_mean 27324.0
service redis cpu_seconds 0.158597 rss_kib_peak 24224 rss_kib_mean 24168.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p1-b
service control-api cpu_seconds 0.341196 rss_kib_peak 16776 rss_kib_mean 16641.14285714286
service device-1 cpu_seconds 0.02934 rss_kib_peak 16192 rss_kib_mean 16163.42857142857
service device-2 cpu_seconds 0.027986 rss_kib_peak 15996 rss_kib_mean 15994.857142857143
service device-3 cpu_seconds 0.0296 rss_kib_peak 15896 rss_kib_mean 15892.0
service device-4 cpu_seconds 0.028268 rss_kib_peak 15888 rss_kib_mean 15888.0
service dispatcher cpu_seconds 0.172933 rss_kib_peak 17008 rss_kib_mean 16736.571428571428
service gateway-a cpu_seconds 0.157293 rss_kib_peak 20416 rss_kib_mean 20074.285714285714
service gateway-b cpu_seconds 0.072154 rss_kib_peak 14188 rss_kib_mean 14178.857142857143
service postgres cpu_seconds 0.747521 rss_kib_peak 26508 rss_kib_mean 26508.0
service redis cpu_seconds 0.211503 rss_kib_peak 23792 rss_kib_mean 23722.285714285714
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p2-a
service control-api cpu_seconds 0.315324 rss_kib_peak 16980 rss_kib_mean 16758.0
service device-1 cpu_seconds 0.025287 rss_kib_peak 16320 rss_kib_mean 16320.0
service device-2 cpu_seconds 0.025807 rss_kib_peak 16332 rss_kib_mean 16282.0
service device-3 cpu_seconds 0.024651 rss_kib_peak 16272 rss_kib_mean 16271.333333333334
service device-4 cpu_seconds 0.025216 rss_kib_peak 16104 rss_kib_mean 16091.333333333334
service dispatcher cpu_seconds 0.155356 rss_kib_peak 16860 rss_kib_mean 16856.0
service gateway-a cpu_seconds 0.147695 rss_kib_peak 20544 rss_kib_mean 20408.666666666668
service gateway-b cpu_seconds 0.073547 rss_kib_peak 15096 rss_kib_mean 15082.666666666666
service postgres cpu_seconds 0.680391 rss_kib_peak 27232 rss_kib_mean 27232.0
service redis cpu_seconds 0.169583 rss_kib_peak 24296 rss_kib_mean 24240.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p2-b
service control-api cpu_seconds 0.313004 rss_kib_peak 16900 rss_kib_mean 16755.333333333332
service device-1 cpu_seconds 0.023822 rss_kib_peak 16128 rss_kib_mean 16128.0
service device-2 cpu_seconds 0.023068 rss_kib_peak 15916 rss_kib_mean 15914.666666666666
service device-3 cpu_seconds 0.02282 rss_kib_peak 16216 rss_kib_mean 16216.0
service device-4 cpu_seconds 0.023503 rss_kib_peak 16304 rss_kib_mean 16300.666666666666
service dispatcher cpu_seconds 0.14479 rss_kib_peak 16864 rss_kib_mean 16864.0
service gateway-a cpu_seconds 0.146705 rss_kib_peak 20624 rss_kib_mean 20624.0
service gateway-b cpu_seconds 0.081274 rss_kib_peak 15044 rss_kib_mean 15036.666666666666
service postgres cpu_seconds 0.663387 rss_kib_peak 26884 rss_kib_mean 26884.0
service redis cpu_seconds 0.180361 rss_kib_peak 24372 rss_kib_mean 24319.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p3-a
service control-api cpu_seconds 0.622711 rss_kib_peak 16728 rss_kib_mean 16728.0
service device-1 cpu_seconds 0.048501 rss_kib_peak 16292 rss_kib_mean 16292.0
service device-2 cpu_seconds 0.052078 rss_kib_peak 16164 rss_kib_mean 16163.333333333334
service device-3 cpu_seconds 0.054447 rss_kib_peak 16332 rss_kib_mean 16301.333333333334
service device-4 cpu_seconds 0.055879 rss_kib_peak 16264 rss_kib_mean 16263.333333333334
service dispatcher cpu_seconds 0.318822 rss_kib_peak 16780 rss_kib_mean 16780.0
service gateway-a cpu_seconds 0.238296 rss_kib_peak 20552 rss_kib_mean 20440.0
service gateway-b cpu_seconds 0.091344 rss_kib_peak 15132 rss_kib_mean 15116.0
service postgres cpu_seconds 1.0056 rss_kib_peak 27020 rss_kib_mean 27020.0
service redis cpu_seconds 0.280235 rss_kib_peak 24472 rss_kib_mean 24415.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p3-b
service control-api cpu_seconds 0.891566 rss_kib_peak 16900 rss_kib_mean 16779.428571428572
service device-1 cpu_seconds 0.084293 rss_kib_peak 16244 rss_kib_mean 16232.57142857143
service device-2 cpu_seconds 0.087074 rss_kib_peak 15940 rss_kib_mean 15938.857142857143
service device-3 cpu_seconds 0.08093 rss_kib_peak 16368 rss_kib_mean 16277.142857142857
service device-4 cpu_seconds 0.085238 rss_kib_peak 16364 rss_kib_mean 16306.285714285714
service dispatcher cpu_seconds 0.376359 rss_kib_peak 17048 rss_kib_mean 16862.285714285714
service gateway-a cpu_seconds 0.294411 rss_kib_peak 20512 rss_kib_mean 20512.0
service gateway-b cpu_seconds 0.089947 rss_kib_peak 15160 rss_kib_mean 15145.142857142857
service postgres cpu_seconds 1.423694 rss_kib_peak 27536 rss_kib_mean 27536.0
service redis cpu_seconds 0.352411 rss_kib_peak 24356 rss_kib_mean 24286.285714285714
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p4-a
service control-api cpu_seconds 0.278505 rss_kib_peak 16764 rss_kib_mean 16651.333333333332
service device-1 cpu_seconds 0.022096 rss_kib_peak 16160 rss_kib_mean 16158.666666666666
service device-2 cpu_seconds 0.022283 rss_kib_peak 16056 rss_kib_mean 16008.666666666666
service device-3 cpu_seconds 0.023032 rss_kib_peak 16336 rss_kib_mean 16232.0
service device-4 cpu_seconds 0.02343 rss_kib_peak 16356 rss_kib_mean 16273.333333333334
service dispatcher cpu_seconds 0.141119 rss_kib_peak 16748 rss_kib_mean 16748.0
service gateway-a cpu_seconds 0.138456 rss_kib_peak 20504 rss_kib_mean 20496.0
service gateway-b cpu_seconds 0.071304 rss_kib_peak 15040 rss_kib_mean 15018.666666666666
service postgres cpu_seconds 0.651766 rss_kib_peak 27288 rss_kib_mean 27288.0
service redis cpu_seconds 0.172752 rss_kib_peak 24472 rss_kib_mean 24414.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-aa-p4-b
service control-api cpu_seconds 0.275368 rss_kib_peak 16780 rss_kib_mean 16748.0
service device-1 cpu_seconds 0.022198 rss_kib_peak 16288 rss_kib_mean 16256.0
service device-2 cpu_seconds 0.022495 rss_kib_peak 16300 rss_kib_mean 16196.666666666666
service device-3 cpu_seconds 0.022307 rss_kib_peak 16020 rss_kib_mean 16019.333333333334
service device-4 cpu_seconds 0.021966 rss_kib_peak 16184 rss_kib_mean 16182.666666666666
service dispatcher cpu_seconds 0.135877 rss_kib_peak 16684 rss_kib_mean 16684.0
service gateway-a cpu_seconds 0.137491 rss_kib_peak 20336 rss_kib_mean 20336.0
service gateway-b cpu_seconds 0.071939 rss_kib_peak 15148 rss_kib_mean 15111.333333333334
service postgres cpu_seconds 0.648121 rss_kib_peak 27412 rss_kib_mean 27412.0
service redis cpu_seconds 0.149833 rss_kib_peak 24452 rss_kib_mean 24398.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-gj-p0-go
service control-api cpu_seconds 0.53461 rss_kib_peak 16676 rss_kib_mean 16516.666666666668
service device-1 cpu_seconds 0.044953 rss_kib_peak 16228 rss_kib_mean 16225.333333333334
service device-2 cpu_seconds 0.042185 rss_kib_peak 16344 rss_kib_mean 16342.0
service device-3 cpu_seconds 0.04092 rss_kib_peak 16228 rss_kib_mean 16226.666666666666
service device-4 cpu_seconds 0.0417 rss_kib_peak 15956 rss_kib_mean 15955.333333333334
service dispatcher cpu_seconds 0.275092 rss_kib_peak 16788 rss_kib_mean 16788.0
service gateway-a cpu_seconds 0.21347 rss_kib_peak 21152 rss_kib_mean 20888.666666666668
service gateway-b cpu_seconds 0.086812 rss_kib_peak 15064 rss_kib_mean 15049.333333333334
service postgres cpu_seconds 0.983032 rss_kib_peak 27284 rss_kib_mean 27284.0
service redis cpu_seconds 0.233149 rss_kib_peak 24528 rss_kib_mean 24470.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r6-gj-p0-java
service control-api cpu_seconds 0.4134 rss_kib_peak 221636 rss_kib_mean 221623.33333333334
service device-1 cpu_seconds 0.026977 rss_kib_peak 15948 rss_kib_mean 15846.666666666666
service device-2 cpu_seconds 0.024359 rss_kib_peak 16240 rss_kib_mean 16240.0
service device-3 cpu_seconds 0.024849 rss_kib_peak 16188 rss_kib_mean 16188.0
service device-4 cpu_seconds 0.024637 rss_kib_peak 16060 rss_kib_mean 16016.0
service dispatcher cpu_seconds 0.241713 rss_kib_peak 199004 rss_kib_mean 198969.33333333334
service gateway-a cpu_seconds 0.299234 rss_kib_peak 216708 rss_kib_mean 216688.0
service gateway-b cpu_seconds 0.119148 rss_kib_peak 189668 rss_kib_mean 189566.0
service postgres cpu_seconds 0.692254 rss_kib_peak 27284 rss_kib_mean 27284.0
service redis cpu_seconds 0.180575 rss_kib_peak 24408 rss_kib_mean 24356.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0

## Superseded

Earlier self-tests on an older code fingerprint. Kept and listed; not counted above.

| copy | kind | start | verdict | cause |
| --- | --- | --- | --- | --- |
| perf/p4-2-r1-aa-p0-a | aa | 2026-12-05T04:03:45.163862Z | passed | - |
| perf/p4-2-r1-frozen | frozen | 2026-12-05T04:01:05.236431Z | passed | - |
| perf/p4-2-r2-aa-p0-a | aa | 2026-12-05T04:24:23.185387Z | passed | - |
| perf/p4-2-r2-aa-p0-b | aa | 2026-12-05T04:26:53.851704Z | passed | - |
| perf/p4-2-r2-aa-p1-a | aa | 2026-12-05T04:31:54.896812Z | passed | - |
| perf/p4-2-r2-aa-p1-b | aa | 2026-12-05T04:29:24.548819Z | passed | - |
| perf/p4-2-r2-aa-p2-a | aa | 2026-12-05T04:34:25.346016Z | passed | - |
| perf/p4-2-r2-aa-p2-b | aa | 2026-12-05T04:36:57.598887Z | passed | - |
| perf/p4-2-r2-aa-p3-a | aa | 2026-12-05T04:41:59.989940Z | passed | - |
| perf/p4-2-r2-aa-p3-b | aa | 2026-12-05T04:39:28.827756Z | passed | - |
| perf/p4-2-r2-aa-p4-a | aa | 2026-12-05T04:44:30.947039Z | passed | - |
| perf/p4-2-r2-aa-p4-b | aa | 2026-12-05T04:47:00.108039Z | passed | - |
| perf/p4-2-r2-frozen | frozen | 2026-12-05T04:21:49.814814Z | passed | - |
| perf/p4-2-r2-gj-p0-go | go-vs-java | 2026-12-05T04:52:31.760160Z | passed | - |
| perf/p4-2-r2-gj-p0-java | go-vs-java | 2026-12-05T04:55:02.131749Z | passed | - |
| perf/p4-2-r3-aa-p0-a | aa | 2026-12-05T05:05:24.825574Z | passed | - |
| perf/p4-2-r3-aa-p0-b | aa | 2026-12-05T05:07:55.239467Z | passed | - |
| perf/p4-2-r3-aa-p1-a | aa | 2026-12-05T05:12:55.661986Z | passed | - |
| perf/p4-2-r3-aa-p1-b | aa | 2026-12-05T05:10:25.268007Z | passed | - |
| perf/p4-2-r3-aa-p2-a | aa | 2026-12-05T05:15:25.775737Z | passed | - |
| perf/p4-2-r3-aa-p2-b | aa | 2026-12-05T05:17:57.324955Z | passed | - |
| perf/p4-2-r3-aa-p3-a | aa | 2026-12-05T05:22:58.498133Z | passed | - |
| perf/p4-2-r3-aa-p3-b | aa | 2026-12-05T05:20:26.688823Z | passed | - |
| perf/p4-2-r3-aa-p4-a | aa | 2026-12-05T05:25:28.901457Z | passed | - |
| perf/p4-2-r3-aa-p4-b | aa | 2026-12-05T05:27:59.803319Z | passed | - |
| perf/p4-2-r3-frozen | frozen | 2026-12-05T05:02:53.591155Z | passed | - |
| perf/p4-2-r3-gj-p0-go | go-vs-java | 2026-12-05T05:32:58.334579Z | passed | - |
| perf/p4-2-r3-gj-p0-java | go-vs-java | 2026-12-05T05:35:29.509461Z | passed | - |
| perf/p4-2-r4-aa-p0-a | aa | 2026-12-05T05:57:33.939004Z | passed | - |
| perf/p4-2-r4-aa-p0-b | aa | 2026-12-05T06:00:04.450824Z | passed | - |
| perf/p4-2-r4-aa-p1-a | aa | 2026-12-05T06:05:06.340572Z | passed | - |
| perf/p4-2-r4-aa-p1-b | aa | 2026-12-05T06:02:35.653340Z | passed | - |
| perf/p4-2-r4-aa-p2-a | aa | 2026-12-05T06:07:39.193842Z | passed | - |
| perf/p4-2-r4-aa-p2-b | aa | 2026-12-05T06:10:09.468640Z | passed | - |
| perf/p4-2-r4-aa-p3-a | aa | 2026-12-05T06:15:10.369287Z | passed | - |
| perf/p4-2-r4-aa-p3-b | aa | 2026-12-05T06:12:39.796125Z | passed | - |
| perf/p4-2-r4-aa-p4-a | aa | 2026-12-05T06:17:41.952762Z | passed | - |
| perf/p4-2-r4-aa-p4-b | aa | 2026-12-05T06:21:17.719083Z | passed | - |
| perf/p4-2-r4-frozen | frozen | 2026-12-05T05:55:03.690906Z | passed | - |
| perf/p4-2-r4-gj-p0-go | go-vs-java | 2026-12-05T06:23:48.864915Z | passed | - |
| perf/p4-2-r4-gj-p0-java | go-vs-java | 2026-12-05T06:26:19.492502Z | passed | - |
| perf/p4-2-r5-aa-p0-a | aa | 2026-12-05T07:33:36.258302Z | passed | - |
| perf/p4-2-r5-aa-p0-b | aa | 2026-12-05T07:36:08.706760Z | passed | - |
| perf/p4-2-r5-aa-p1-a | aa | 2026-12-05T07:41:11.745027Z | passed | - |
| perf/p4-2-r5-aa-p1-b | aa | 2026-12-05T07:38:40.222869Z | passed | - |
| perf/p4-2-r5-aa-p2-a | aa | 2026-12-05T07:43:42.381082Z | passed | - |
| perf/p4-2-r5-aa-p2-b | aa | 2026-12-05T07:46:13.169422Z | passed | - |
| perf/p4-2-r5-aa-p3-a | aa | 2026-12-05T07:51:13.793376Z | passed | - |
| perf/p4-2-r5-aa-p3-b | aa | 2026-12-05T07:48:43.589786Z | passed | - |
| perf/p4-2-r5-aa-p4-a | aa | 2026-12-05T07:53:44.579586Z | passed | - |
| perf/p4-2-r5-aa-p4-b | aa | 2026-12-05T08:07:08.109443Z | passed | - |
| perf/p4-2-r5-frozen | frozen | 2026-12-05T07:31:06.047722Z | passed | - |
| perf/p4-2-r5-gj-p0-go | go-vs-java | 2026-12-05T08:09:38.986082Z | passed | - |
| perf/p4-2-r5-gj-p0-java | go-vs-java | 2026-12-05T08:12:09.253809Z | passed | - |
| closedloop/p4-2-r1-aa | aa | 2026-12-05T04:03:45.163862Z | failed | postgres: window is not covered |
| closedloop/p4-2-r2-aa | aa | 2026-12-05T04:24:23.185387Z | completed | - |
| closedloop/p4-2-r2-gj | go-vs-java | 2026-12-05T04:52:31.760160Z | completed | - |
| closedloop/p4-2-r3-aa | aa | 2026-12-05T05:05:24.825574Z | completed | - |
| closedloop/p4-2-r3-gj | go-vs-java | 2026-12-05T05:32:58.334579Z | completed | - |
| closedloop/p4-2-r4-aa | aa | 2026-12-05T05:57:33.939004Z | completed | - |
| closedloop/p4-2-r4-gj | go-vs-java | 2026-12-05T06:23:48.864915Z | completed | - |
| closedloop/p4-2-r5-aa | aa | 2026-12-05T07:33:36.258302Z | completed | - |
| closedloop/p4-2-r5-gj | go-vs-java | 2026-12-05T08:09:38.986082Z | completed | - |
