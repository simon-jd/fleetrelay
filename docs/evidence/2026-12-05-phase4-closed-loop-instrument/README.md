# Closed-loop instrument self-test

Prefix: p4-2-r10-
Plan: frozen, then A/A, then Go/Java, then Java A/A.
Every instrument run read prereg.json (SHA-256 52b6f77773f4208f1ca06ee24e057b264720b85c06df38500e7dcac979ee0900) when it started.

These are instrument checks from a non-exclusive window. The differential uses the Go A/A noise; the Java A/A noise is descriptive. They are not results and not decision thresholds.

## Attempts

| label | kind | start | verdict | cause |
| --- | --- | --- | --- | --- |
| p4-2-r10-frozen | frozen | 2026-12-05T17:19:49.401702Z | passed | - |
| p4-2-r10-aa | aa | 2026-12-05T17:22:21.087857Z | completed | - |
| p4-2-r10-aa-p0-a | aa | 2026-12-05T17:22:21.087857Z | passed | - |
| p4-2-r10-aa-p0-b | aa | 2026-12-05T17:24:51.542812Z | passed | - |
| p4-2-r10-aa-p1-b | aa | 2026-12-05T17:27:21.780415Z | passed | - |
| p4-2-r10-aa-p1-a | aa | 2026-12-05T17:29:51.970753Z | passed | - |
| p4-2-r10-aa-p2-a | aa | 2026-12-05T17:32:22.774588Z | passed | - |
| p4-2-r10-aa-p2-b | aa | 2026-12-05T17:34:54.136108Z | passed | - |
| p4-2-r10-aa-p3-b | aa | 2026-12-05T17:37:24.874295Z | passed | - |
| p4-2-r10-aa-p3-a | aa | 2026-12-05T17:39:56.080615Z | passed | - |
| p4-2-r10-aa-p4-a | aa | 2026-12-05T17:42:27.567909Z | passed | - |
| p4-2-r10-aa-p4-b | aa | 2026-12-05T17:44:58.757685Z | passed | - |
| p4-2-r10-gj | go-vs-java | 2026-12-05T17:47:29.367300Z | completed | - |
| p4-2-r10-gj-p0-go | go-vs-java | 2026-12-05T17:47:29.367300Z | passed | - |
| p4-2-r10-gj-p0-java | go-vs-java | 2026-12-05T17:49:58.438011Z | passed | - |
| p4-2-r10-aaj | aa | 2026-12-05T17:52:32.821402Z | completed | - |
| p4-2-r10-aaj-p0-a | aa | 2026-12-05T17:52:32.821402Z | passed | - |
| p4-2-r10-aaj-p0-b | aa | 2026-12-05T17:55:08.149048Z | passed | - |

## A/A noise

per-pair differences: 0.06790217012166977, -0.02356917504221201, 0.0541569497436285, -0.018817709758877754, 0.012863190844655037
range: 0.09147134516388178
maximum absolute difference: 0.06790217012166977

## Java A/A noise

attempt: p4-2-r10-aaj
per-pair differences: -0.03336838912218809
range: 0.0
maximum absolute difference: 0.03336838912218809

## Differential

median_frozen: 0.26157507486641407
median_instrument: 0.3030106257647276
absolute gap: 0.04143555089831352
verdict: pass

## Go/Java

side go client_submit_to_succeeded_s p50 0.25215134024620056 p95 0.2945427047088742 p99 0.3947752667590976
side go created_to_succeeded_us p50 241469 p95 287043 p99 377441
side go failures 0 timeouts 0
side java client_submit_to_succeeded_s p50 0.25077714398503304 p95 0.2934309057891369 p99 0.31485342094674706
side java created_to_succeeded_us p50 237264 p95 272728 p99 297406
side java failures 0 timeouts 0

## Resources

run p4-2-r10-aa-p0-a
service control-api cpu_seconds 0.306412 rss_kib_peak 17124 rss_kib_mean 16803.333333333332
service device-1 cpu_seconds 0.023768 rss_kib_peak 16476 rss_kib_mean 16475.333333333332
service device-2 cpu_seconds 0.024559 rss_kib_peak 16176 rss_kib_mean 16176.0
service device-3 cpu_seconds 0.023892 rss_kib_peak 16368 rss_kib_mean 16367.333333333334
service device-4 cpu_seconds 0.025321 rss_kib_peak 16256 rss_kib_mean 16254.666666666666
service dispatcher cpu_seconds 0.141591 rss_kib_peak 16740 rss_kib_mean 16740.0
service gateway-a cpu_seconds 0.139911 rss_kib_peak 20436 rss_kib_mean 20393.333333333332
service gateway-b cpu_seconds 0.073539 rss_kib_peak 15112 rss_kib_mean 15105.333333333334
service postgres cpu_seconds 0.672766 rss_kib_peak 26984 rss_kib_mean 26984.0
service redis cpu_seconds 0.177147 rss_kib_peak 24380 rss_kib_mean 24318.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p0-b
service control-api cpu_seconds 0.302297 rss_kib_peak 16748 rss_kib_mean 16622.666666666668
service device-1 cpu_seconds 0.02266 rss_kib_peak 16232 rss_kib_mean 16125.333333333334
service device-2 cpu_seconds 0.02231 rss_kib_peak 16280 rss_kib_mean 16262.0
service device-3 cpu_seconds 0.022507 rss_kib_peak 16072 rss_kib_mean 16023.333333333334
service device-4 cpu_seconds 0.023548 rss_kib_peak 16284 rss_kib_mean 16234.666666666666
service dispatcher cpu_seconds 0.147452 rss_kib_peak 16804 rss_kib_mean 16774.666666666668
service gateway-a cpu_seconds 0.143408 rss_kib_peak 20548 rss_kib_mean 20548.0
service gateway-b cpu_seconds 0.072488 rss_kib_peak 15064 rss_kib_mean 15061.333333333334
service postgres cpu_seconds 0.65545 rss_kib_peak 27136 rss_kib_mean 27136.0
service redis cpu_seconds 0.180881 rss_kib_peak 24544 rss_kib_mean 24493.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p1-a
service control-api cpu_seconds 0.74485 rss_kib_peak 16916 rss_kib_mean 16887.333333333332
service device-1 cpu_seconds 0.074846 rss_kib_peak 16192 rss_kib_mean 16138.666666666666
service device-2 cpu_seconds 0.074311 rss_kib_peak 16284 rss_kib_mean 16281.333333333334
service device-3 cpu_seconds 0.071966 rss_kib_peak 16208 rss_kib_mean 16206.666666666666
service device-4 cpu_seconds 0.074769 rss_kib_peak 16340 rss_kib_mean 16286.666666666666
service dispatcher cpu_seconds 0.352222 rss_kib_peak 16772 rss_kib_mean 16765.333333333332
service gateway-a cpu_seconds 0.267671 rss_kib_peak 20540 rss_kib_mean 20538.666666666668
service gateway-b cpu_seconds 0.094597 rss_kib_peak 15140 rss_kib_mean 15140.0
service postgres cpu_seconds 1.210891 rss_kib_peak 27344 rss_kib_mean 27344.0
service redis cpu_seconds 0.271221 rss_kib_peak 24388 rss_kib_mean 24332.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p1-b
service control-api cpu_seconds 0.333853 rss_kib_peak 16632 rss_kib_mean 16630.0
service device-1 cpu_seconds 0.023336 rss_kib_peak 16312 rss_kib_mean 16311.333333333334
service device-2 cpu_seconds 0.022486 rss_kib_peak 16280 rss_kib_mean 16230.0
service device-3 cpu_seconds 0.023651 rss_kib_peak 16112 rss_kib_mean 16111.333333333334
service device-4 cpu_seconds 0.023259 rss_kib_peak 16192 rss_kib_mean 16191.333333333334
service dispatcher cpu_seconds 0.153189 rss_kib_peak 16696 rss_kib_mean 16676.666666666668
service gateway-a cpu_seconds 0.15386 rss_kib_peak 20668 rss_kib_mean 20604.0
service gateway-b cpu_seconds 0.078239 rss_kib_peak 15204 rss_kib_mean 15197.333333333334
service postgres cpu_seconds 0.686672 rss_kib_peak 27252 rss_kib_mean 27252.0
service redis cpu_seconds 0.166005 rss_kib_peak 24296 rss_kib_mean 24242.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p2-a
service control-api cpu_seconds 0.509858 rss_kib_peak 17076 rss_kib_mean 16912.0
service device-1 cpu_seconds 0.047285 rss_kib_peak 16020 rss_kib_mean 16020.0
service device-2 cpu_seconds 0.043851 rss_kib_peak 15780 rss_kib_mean 15778.666666666666
service device-3 cpu_seconds 0.04497 rss_kib_peak 16296 rss_kib_mean 16278.0
service device-4 cpu_seconds 0.046159 rss_kib_peak 16024 rss_kib_mean 16024.0
service dispatcher cpu_seconds 0.241987 rss_kib_peak 16800 rss_kib_mean 16736.0
service gateway-a cpu_seconds 0.196443 rss_kib_peak 20760 rss_kib_mean 20685.333333333332
service gateway-b cpu_seconds 0.079671 rss_kib_peak 15352 rss_kib_mean 15338.666666666666
service postgres cpu_seconds 0.862722 rss_kib_peak 26968 rss_kib_mean 26968.0
service redis cpu_seconds 0.216515 rss_kib_peak 24456 rss_kib_mean 24399.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p2-b
service control-api cpu_seconds 0.416236 rss_kib_peak 16772 rss_kib_mean 16772.0
service device-1 cpu_seconds 0.037304 rss_kib_peak 16336 rss_kib_mean 16072.666666666666
service device-2 cpu_seconds 0.039516 rss_kib_peak 16316 rss_kib_mean 16314.666666666666
service device-3 cpu_seconds 0.038843 rss_kib_peak 16184 rss_kib_mean 16182.0
service device-4 cpu_seconds 0.039068 rss_kib_peak 16216 rss_kib_mean 16216.0
service dispatcher cpu_seconds 0.198681 rss_kib_peak 16848 rss_kib_mean 16848.0
service gateway-a cpu_seconds 0.182103 rss_kib_peak 20608 rss_kib_mean 20608.0
service gateway-b cpu_seconds 0.078824 rss_kib_peak 15160 rss_kib_mean 15148.0
service postgres cpu_seconds 0.863858 rss_kib_peak 26932 rss_kib_mean 26932.0
service redis cpu_seconds 0.216672 rss_kib_peak 24356 rss_kib_mean 24290.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p3-a
service control-api cpu_seconds 0.494611 rss_kib_peak 16692 rss_kib_mean 16692.0
service device-1 cpu_seconds 0.051373 rss_kib_peak 16144 rss_kib_mean 16122.666666666666
service device-2 cpu_seconds 0.049049 rss_kib_peak 16280 rss_kib_mean 16280.0
service device-3 cpu_seconds 0.0451 rss_kib_peak 16488 rss_kib_mean 16475.333333333332
service device-4 cpu_seconds 0.047749 rss_kib_peak 16348 rss_kib_mean 16345.333333333334
service dispatcher cpu_seconds 0.231447 rss_kib_peak 16868 rss_kib_mean 16868.0
service gateway-a cpu_seconds 0.197033 rss_kib_peak 20764 rss_kib_mean 20622.0
service gateway-b cpu_seconds 0.079968 rss_kib_peak 15244 rss_kib_mean 15234.666666666666
service postgres cpu_seconds 0.945944 rss_kib_peak 27096 rss_kib_mean 27096.0
service redis cpu_seconds 0.221874 rss_kib_peak 24516 rss_kib_mean 24460.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p3-b
service control-api cpu_seconds 0.73496 rss_kib_peak 17080 rss_kib_mean 16788.0
service device-1 cpu_seconds 0.079378 rss_kib_peak 16412 rss_kib_mean 16254.666666666666
service device-2 cpu_seconds 0.078899 rss_kib_peak 16284 rss_kib_mean 16278.666666666666
service device-3 cpu_seconds 0.074723 rss_kib_peak 16280 rss_kib_mean 16278.666666666666
service device-4 cpu_seconds 0.077001 rss_kib_peak 16344 rss_kib_mean 16340.666666666666
service dispatcher cpu_seconds 0.346431 rss_kib_peak 16792 rss_kib_mean 16785.333333333332
service gateway-a cpu_seconds 0.283183 rss_kib_peak 21072 rss_kib_mean 20752.666666666668
service gateway-b cpu_seconds 0.104316 rss_kib_peak 15116 rss_kib_mean 15102.666666666666
service postgres cpu_seconds 1.210874 rss_kib_peak 27108 rss_kib_mean 27108.0
service redis cpu_seconds 0.265935 rss_kib_peak 24452 rss_kib_mean 24394.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p4-a
service control-api cpu_seconds 0.735651 rss_kib_peak 16616 rss_kib_mean 16518.666666666668
service device-1 cpu_seconds 0.075778 rss_kib_peak 16308 rss_kib_mean 16260.0
service device-2 cpu_seconds 0.072454 rss_kib_peak 16452 rss_kib_mean 16357.333333333334
service device-3 cpu_seconds 0.076368 rss_kib_peak 16388 rss_kib_mean 16386.0
service device-4 cpu_seconds 0.072722 rss_kib_peak 16184 rss_kib_mean 16184.0
service dispatcher cpu_seconds 0.296502 rss_kib_peak 17192 rss_kib_mean 16864.0
service gateway-a cpu_seconds 0.229987 rss_kib_peak 20788 rss_kib_mean 20706.666666666668
service gateway-b cpu_seconds 0.059186 rss_kib_peak 15128 rss_kib_mean 15125.333333333334
service postgres cpu_seconds 1.123574 rss_kib_peak 27296 rss_kib_mean 27296.0
service redis cpu_seconds 0.269614 rss_kib_peak 24560 rss_kib_mean 24504.666666666668
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aa-p4-b
service control-api cpu_seconds 0.507721 rss_kib_peak 16908 rss_kib_mean 16721.333333333332
service device-1 cpu_seconds 0.052448 rss_kib_peak 16224 rss_kib_mean 16224.0
service device-2 cpu_seconds 0.052351 rss_kib_peak 16056 rss_kib_mean 16056.0
service device-3 cpu_seconds 0.049827 rss_kib_peak 16052 rss_kib_mean 16051.333333333334
service device-4 cpu_seconds 0.051934 rss_kib_peak 16256 rss_kib_mean 16255.333333333334
service dispatcher cpu_seconds 0.239092 rss_kib_peak 16792 rss_kib_mean 16792.0
service gateway-a cpu_seconds 0.197205 rss_kib_peak 21208 rss_kib_mean 20868.0
service gateway-b cpu_seconds 0.073659 rss_kib_peak 15264 rss_kib_mean 15257.333333333334
service postgres cpu_seconds 0.944713 rss_kib_peak 27360 rss_kib_mean 27360.0
service redis cpu_seconds 0.21078 rss_kib_peak 24460 rss_kib_mean 24400.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aaj-p0-a
service control-api cpu_seconds 0.357271 rss_kib_peak 224440 rss_kib_mean 224429.33333333334
service device-1 cpu_seconds 0.021353 rss_kib_peak 16224 rss_kib_mean 16222.0
service device-2 cpu_seconds 0.020673 rss_kib_peak 16228 rss_kib_mean 16228.0
service device-3 cpu_seconds 0.02122 rss_kib_peak 15956 rss_kib_mean 15944.0
service device-4 cpu_seconds 0.021867 rss_kib_peak 16124 rss_kib_mean 16101.333333333334
service dispatcher cpu_seconds 0.250327 rss_kib_peak 198208 rss_kib_mean 198172.0
service gateway-a cpu_seconds 0.292169 rss_kib_peak 215176 rss_kib_mean 215155.33333333334
service gateway-b cpu_seconds 0.123582 rss_kib_peak 194064 rss_kib_mean 193976.66666666666
service postgres cpu_seconds 0.657806 rss_kib_peak 27184 rss_kib_mean 27184.0
service redis cpu_seconds 0.183281 rss_kib_peak 24404 rss_kib_mean 24351.333333333332
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-aaj-p0-b
service control-api cpu_seconds 0.536731 rss_kib_peak 227776 rss_kib_mean 227746.66666666666
service device-1 cpu_seconds 0.038453 rss_kib_peak 15928 rss_kib_mean 15928.0
service device-2 cpu_seconds 0.033608 rss_kib_peak 16400 rss_kib_mean 16368.0
service device-3 cpu_seconds 0.035799 rss_kib_peak 16216 rss_kib_mean 16216.0
service device-4 cpu_seconds 0.036957 rss_kib_peak 16172 rss_kib_mean 16170.0
service dispatcher cpu_seconds 0.299177 rss_kib_peak 197484 rss_kib_mean 197477.33333333334
service gateway-a cpu_seconds 0.387208 rss_kib_peak 223608 rss_kib_mean 223586.0
service gateway-b cpu_seconds 0.143201 rss_kib_peak 189964 rss_kib_mean 189869.33333333334
service postgres cpu_seconds 0.743555 rss_kib_peak 27088 rss_kib_mean 27088.0
service redis cpu_seconds 0.211999 rss_kib_peak 24292 rss_kib_mean 24234.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-gj-p0-go
service control-api cpu_seconds 0.270755 rss_kib_peak 16968 rss_kib_mean 16815.333333333332
service device-1 cpu_seconds 0.021463 rss_kib_peak 16276 rss_kib_mean 16276.0
service device-2 cpu_seconds 0.021403 rss_kib_peak 16000 rss_kib_mean 16000.0
service device-3 cpu_seconds 0.022188 rss_kib_peak 16252 rss_kib_mean 16250.666666666666
service device-4 cpu_seconds 0.021293 rss_kib_peak 16256 rss_kib_mean 16252.0
service dispatcher cpu_seconds 0.137836 rss_kib_peak 16912 rss_kib_mean 16826.666666666668
service gateway-a cpu_seconds 0.13704 rss_kib_peak 20732 rss_kib_mean 20732.0
service gateway-b cpu_seconds 0.07165 rss_kib_peak 15056 rss_kib_mean 15041.333333333334
service postgres cpu_seconds 0.617195 rss_kib_peak 27076 rss_kib_mean 27076.0
service redis cpu_seconds 0.174415 rss_kib_peak 24444 rss_kib_mean 24390.0
pg control-api peak 4 mean 4.0
pg dispatcher peak 3 mean 3.0
run p4-2-r10-gj-p0-java
service control-api cpu_seconds 0.312937 rss_kib_peak 228492 rss_kib_mean 228475.33333333334
service device-1 cpu_seconds 0.020757 rss_kib_peak 16232 rss_kib_mean 16231.333333333334
service device-2 cpu_seconds 0.020483 rss_kib_peak 16100 rss_kib_mean 16014.666666666666
service device-3 cpu_seconds 0.020769 rss_kib_peak 16140 rss_kib_mean 16138.0
service device-4 cpu_seconds 0.019437 rss_kib_peak 16152 rss_kib_mean 16152.0
service dispatcher cpu_seconds 0.299396 rss_kib_peak 195100 rss_kib_mean 195081.33333333334
service gateway-a cpu_seconds 0.331065 rss_kib_peak 218540 rss_kib_mean 218520.0
service gateway-b cpu_seconds 0.116922 rss_kib_peak 186956 rss_kib_mean 186880.66666666666
service postgres cpu_seconds 0.605698 rss_kib_peak 27420 rss_kib_mean 27420.0
service redis cpu_seconds 0.174162 rss_kib_peak 24356 rss_kib_mean 24303.333333333332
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
| perf/p4-2-r6-aa-p0-a | aa | 2026-12-05T09:32:40.688948Z | passed | - |
| perf/p4-2-r6-aa-p0-b | aa | 2026-12-05T09:35:11.077611Z | passed | - |
| perf/p4-2-r6-aa-p1-a | aa | 2026-12-05T09:44:20.941175Z | passed | - |
| perf/p4-2-r6-aa-p1-b | aa | 2026-12-05T09:41:49.673988Z | passed | - |
| perf/p4-2-r6-aa-p2-a | aa | 2026-12-05T09:46:51.084295Z | passed | - |
| perf/p4-2-r6-aa-p2-b | aa | 2026-12-05T09:49:21.278628Z | passed | - |
| perf/p4-2-r6-aa-p3-a | aa | 2026-12-05T09:54:22.297551Z | passed | - |
| perf/p4-2-r6-aa-p3-b | aa | 2026-12-05T09:51:51.471480Z | passed | - |
| perf/p4-2-r6-aa-p4-a | aa | 2026-12-05T09:56:52.671482Z | passed | - |
| perf/p4-2-r6-aa-p4-b | aa | 2026-12-05T09:59:22.819267Z | passed | - |
| perf/p4-2-r6-frozen | frozen | 2026-12-05T09:30:10.170102Z | passed | - |
| perf/p4-2-r6-gj-p0-go | go-vs-java | 2026-12-05T10:01:52.990567Z | passed | - |
| perf/p4-2-r6-gj-p0-java | go-vs-java | 2026-12-05T10:04:23.202642Z | passed | - |
| perf/p4-2-r7-aa-p0-a | aa | 2026-12-05T11:48:56.674914Z | passed | - |
| perf/p4-2-r7-aa-p0-b | aa | 2026-12-05T11:51:27.561247Z | passed | - |
| perf/p4-2-r7-aa-p1-a | aa | 2026-12-05T11:56:28.828722Z | passed | - |
| perf/p4-2-r7-aa-p1-b | aa | 2026-12-05T11:53:58.236416Z | passed | - |
| perf/p4-2-r7-aa-p2-a | aa | 2026-12-05T11:58:59.061242Z | passed | - |
| perf/p4-2-r7-aa-p2-b | aa | 2026-12-05T12:01:29.426370Z | passed | - |
| perf/p4-2-r7-aa-p3-a | aa | 2026-12-05T12:06:32.698407Z | passed | - |
| perf/p4-2-r7-aa-p3-b | aa | 2026-12-05T12:04:00.768231Z | passed | - |
| perf/p4-2-r7-aa-p4-a | aa | 2026-12-05T12:09:03.890789Z | passed | - |
| perf/p4-2-r7-aa-p4-b | aa | 2026-12-05T12:11:34.895842Z | passed | - |
| perf/p4-2-r7-aaj-p0-a | aa | 2026-12-05T12:22:18.190533Z | passed | - |
| perf/p4-2-r7-aaj-p0-b | aa | 2026-12-05T12:24:55.212877Z | passed | - |
| perf/p4-2-r7-frozen | frozen | 2026-12-05T11:46:24.409727Z | passed | - |
| perf/p4-2-r7-gj-p0-go | go-vs-java | 2026-12-05T12:17:10.039519Z | passed | - |
| perf/p4-2-r7-gj-p0-java | go-vs-java | 2026-12-05T12:19:39.943487Z | passed | - |
| perf/p4-2-r8-aa-p0-a | aa | 2026-12-05T14:02:07.226737Z | passed | - |
| perf/p4-2-r8-aa-p0-b | aa | 2026-12-05T14:04:40.235964Z | passed | - |
| perf/p4-2-r8-aa-p1-a | aa | 2026-12-05T14:09:41.224624Z | passed | - |
| perf/p4-2-r8-aa-p1-b | aa | 2026-12-05T14:07:10.591733Z | passed | - |
| perf/p4-2-r8-aa-p2-a | aa | 2026-12-05T14:12:11.712335Z | passed | - |
| perf/p4-2-r8-aa-p2-b | aa | 2026-12-05T14:14:42.184523Z | passed | - |
| perf/p4-2-r8-aa-p3-a | aa | 2026-12-05T14:19:46.635217Z | passed | - |
| perf/p4-2-r8-aa-p3-b | aa | 2026-12-05T14:17:13.745630Z | passed | - |
| perf/p4-2-r8-aa-p4-a | aa | 2026-12-05T14:22:17.367844Z | passed | - |
| perf/p4-2-r8-aa-p4-b | aa | 2026-12-05T14:24:48.116064Z | passed | - |
| perf/p4-2-r8-aaj-p0-a | aa | 2026-12-05T14:32:25.640638Z | passed | - |
| perf/p4-2-r8-aaj-p0-b | aa | 2026-12-05T14:35:01.459351Z | passed | - |
| perf/p4-2-r8-frozen | frozen | 2026-12-05T13:59:33.903483Z | passed | - |
| perf/p4-2-r8-gj-p0-go | go-vs-java | 2026-12-05T14:27:18.957873Z | passed | - |
| perf/p4-2-r8-gj-p0-java | go-vs-java | 2026-12-05T14:29:49.506592Z | passed | - |
| perf/p4-2-r9-aa-p0-a | aa | 2026-12-05T15:08:35.710111Z | passed | - |
| perf/p4-2-r9-aa-p0-b | aa | 2026-12-05T15:11:07.316435Z | passed | - |
| perf/p4-2-r9-aa-p1-a | aa | 2026-12-05T15:16:09.137509Z | passed | - |
| perf/p4-2-r9-aa-p1-b | aa | 2026-12-05T15:13:37.816424Z | passed | - |
| perf/p4-2-r9-aa-p2-a | aa | 2026-12-05T15:18:40.020358Z | passed | - |
| perf/p4-2-r9-aa-p2-b | aa | 2026-12-05T15:21:10.865195Z | passed | - |
| perf/p4-2-r9-aa-p3-a | aa | 2026-12-05T15:26:09.484566Z | passed | - |
| perf/p4-2-r9-aa-p3-b | aa | 2026-12-05T15:23:40.044458Z | passed | - |
| perf/p4-2-r9-aa-p4-a | aa | 2026-12-05T15:29:09.377530Z | passed | - |
| perf/p4-2-r9-aa-p4-b | aa | 2026-12-05T15:31:38.693863Z | passed | - |
| perf/p4-2-r9-aaj-p0-a | aa | 2026-12-05T15:39:16.687744Z | passed | - |
| perf/p4-2-r9-aaj-p0-b | aa | 2026-12-05T15:41:52.857053Z | passed | - |
| perf/p4-2-r9-frozen | frozen | 2026-12-05T15:06:00.278716Z | passed | - |
| perf/p4-2-r9-gj-p0-go | go-vs-java | 2026-12-05T15:34:09.352664Z | passed | - |
| perf/p4-2-r9-gj-p0-java | go-vs-java | 2026-12-05T15:36:39.977293Z | passed | - |
| closedloop/p4-2-r1-aa | aa | 2026-12-05T04:03:45.163862Z | failed | postgres: window is not covered |
| closedloop/p4-2-r2-aa | aa | 2026-12-05T04:24:23.185387Z | completed | - |
| closedloop/p4-2-r2-gj | go-vs-java | 2026-12-05T04:52:31.760160Z | completed | - |
| closedloop/p4-2-r3-aa | aa | 2026-12-05T05:05:24.825574Z | completed | - |
| closedloop/p4-2-r3-gj | go-vs-java | 2026-12-05T05:32:58.334579Z | completed | - |
| closedloop/p4-2-r4-aa | aa | 2026-12-05T05:57:33.939004Z | completed | - |
| closedloop/p4-2-r4-gj | go-vs-java | 2026-12-05T06:23:48.864915Z | completed | - |
| closedloop/p4-2-r5-aa | aa | 2026-12-05T07:33:36.258302Z | completed | - |
| closedloop/p4-2-r5-gj | go-vs-java | 2026-12-05T08:09:38.986082Z | completed | - |
| closedloop/p4-2-r6-aa | aa | 2026-12-05T09:32:40.688948Z | completed | - |
| closedloop/p4-2-r6-gj | go-vs-java | 2026-12-05T10:01:52.990567Z | completed | - |
| closedloop/p4-2-r7-aa | aa | 2026-12-05T11:48:56.674914Z | completed | - |
| closedloop/p4-2-r7-aaj | aa | 2026-12-05T12:22:18.190533Z | completed | - |
| closedloop/p4-2-r7-gj | go-vs-java | 2026-12-05T12:17:10.039519Z | completed | - |
| closedloop/p4-2-r8-aa | aa | 2026-12-05T14:02:07.226737Z | completed | - |
| closedloop/p4-2-r8-aaj | aa | 2026-12-05T14:32:25.640638Z | completed | - |
| closedloop/p4-2-r8-gj | go-vs-java | 2026-12-05T14:27:18.957873Z | completed | - |
| closedloop/p4-2-r9-aa | aa | 2026-12-05T15:08:35.710111Z | completed | - |
| closedloop/p4-2-r9-aaj | aa | 2026-12-05T15:39:16.687744Z | completed | - |
| closedloop/p4-2-r9-gj | go-vs-java | 2026-12-05T15:34:09.352664Z | completed | - |

Preregistrations read by superseded runs:

- superseded/prereg/020331351c0132de9db6436424c8cfebf4665b545fce5e273663ba097d3cd7bf.json
- superseded/prereg/050b52958e0060a67d74d05f5b121902fa7e2e0df1b2b2127f34facac3b0c27c.json
- superseded/prereg/f66b583fc9e7f87202d5c0f781b5cfad5f7c7387c7e05cbd28d7ddd48f774fc3.json
