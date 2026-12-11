# P5-7 evidence: virtual threads against platform thread pools

prereg.json SHA-256 `172043b930058a0a6d68cc3a5c4bfdcb1941fb372ca34f9fb0d20cbb05a68b49`; `python3 -B check.py` recomputes every figure below.

Fingerprint `b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb`.
Preregistered Git SHA `d4f88388646749b4632f1aa08d1e5ac6734be99a`.

Window s4 ran under the preregistration kept as `superseded/prereg-s4.json` (SHA-256 `4d1b0a8686d8b64b5cbfb266ab0cd9ec44218fe8bb095bc7a1fe5f428f4d9a04`), superseded by amendment AM5: its fit runs are kept (their cells are the same in both documents) and its 80 sweep sides, refused at setup before any service started, are void and stay in the denominator.

Attempts in the denominator: 268.

| label | area | status | cause |
|---|---|---|---|
| p5-7-cal-c100-platform-s1-t1 | calibration | held | held |
| p5-7-cal-c100-platform-s1-t2 | calibration | held | held |
| p5-7-cal-c100-platform-t1 | calibration | held | held |
| p5-7-cal-c100-platform-t2 | calibration | memory | runner failed exit 1: loadgen conn.csv: second 2641449 sum 50 != sessions 100; conn.csv: second 2641451 sum 0 != sessions 100; conn.csv: second 2641452 sum 0 != sessions 100; conn.csv: second 2641453 sum 0 != sessions 100; conn.csv: second 2641454 sum 0 != sessions 100; conn.csv: second 2641455 sum 0 != sessions 100; conn.csv: second 2641456 sum 0 != sessions 100; conn.csv: second 2641457 sum 50 != sessions 100; 300 reconnects; killed at or exited on the memory limit: gateway-a, gateway-b |
| p5-7-cal-c100-virtual-s1-t1 | calibration | held | held |
| p5-7-cal-c100-virtual-s1-t2 | calibration | held | held |
| p5-7-cal-c100-virtual-t1 | calibration | held | held |
| p5-7-cal-c100-virtual-t2 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h0-t1-s1000 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: gateway-a, gateway-b"}, {"cause": "pids", "evidence": "streams refused or dropped while connecting (platform permits A = 5042 per gateway): {'reconnects': 22500, 'failure': None}"}, {"cause": "errors", "evidence": "attempt exited 1; summary is void: clock check; 32 steady timeouts; steady errors {'grpc_UNAVAILABLE': 13500, 'http_422': 5968}"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h0-t1-s250 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h0-t1-s500 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h0-t2-s100 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t2-s1000 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: gateway-a, gateway-b"}, {"cause": "errors", "evidence": "attempt exited 1; summary is void: clock check; 380 steady timeouts; steady errors {'grpc_UNAVAILABLE': 13500, 'http_422': 5588, 'status_UNRESOLVED': 2}; 23000 device reconnections without a stream refusal"}, {"cause": "latency", "evidence": "steady ack p99 58720255 us is above 3000000 us"}] |
| p5-7-cal-csw-platform-h0-t2-s250 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t2-s500 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t3-s100 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t3-s1000 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: gateway-a, gateway-b"}, {"cause": "errors", "evidence": "attempt exited 1; summary is void: clock check; 347 steady timeouts; steady errors {'grpc_UNAVAILABLE': 14000, 'http_422': 5601, 'status_UNRESOLVED': 2}; 23000 device reconnections without a stream refusal"}] |
| p5-7-cal-csw-platform-h0-t3-s250 | calibration | held | held |
| p5-7-cal-csw-platform-h0-t3-s500 | calibration | held | held |
| p5-7-cal-csw-platform-h1-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h1-t1-s1000 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: gateway-a, gateway-b"}, {"cause": "pids", "evidence": "streams refused or dropped while connecting (platform permits A = 5042 per gateway): {'reconnects': 23000, 'failure': None}"}, {"cause": "errors", "evidence": "attempt exited 1; summary is void: clock check; 176 steady timeouts; steady errors {'grpc_UNAVAILABLE': 14000, 'http_422': 2824}"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h1-t1-s250 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h1-t1-s500 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h2-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h2-t1-s1000 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: gateway-a, gateway-b"}, {"cause": "pids", "evidence": "streams refused or dropped while connecting (platform permits A = 5042 per gateway): {'reconnects': 23000, 'failure': None}"}, {"cause": "errors", "evidence": "attempt exited 1; summary is void: clock check; 66 steady timeouts; steady errors {'grpc_UNAVAILABLE': 14000, 'http_422': 1425, 'status_UNRESOLVED': 1}"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h2-t1-s250 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-platform-h2-t1-s500 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h0-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h0-t1-s250 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: control-api"}, {"cause": "pids", "evidence": "streams refused or dropped while connecting (virtual mode): {'reconnects': 6, 'failure': None}"}, {"cause": "errors", "evidence": "attempt exited 1; steady errors {'grpc_UNAVAILABLE': 4, 'grpc_UNKNOWN': 2, 'http_io': 63}"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h0-t2-s100 | calibration | held | held |
| p5-7-cal-csw-virtual-h0-t2-s250 | calibration | held | held |
| p5-7-cal-csw-virtual-h0-t2-s500 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: control-api"}, {"cause": "errors", "evidence": "attempt exited 1; 12 device reconnections without a stream refusal"}] |
| p5-7-cal-csw-virtual-h0-t3-s100 | calibration | held | held |
| p5-7-cal-csw-virtual-h0-t3-s250 | calibration | held | held |
| p5-7-cal-csw-virtual-h0-t3-s500 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: control-api"}, {"cause": "errors", "evidence": "attempt exited 1; 6 device reconnections without a stream refusal"}] |
| p5-7-cal-csw-virtual-h1-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h1-t1-s250 | calibration | jvm-records | [{"cause": "errors", "evidence": "attempt exited 1"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h2-t1-s100 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h2-t1-s1000 | calibration | after-break | run after the break (p5-7-cal-csw-virtual-h2-t1-s500); left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h2-t1-s250 | calibration | held | held; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-csw-virtual-h2-t1-s500 | calibration | thread-model | [{"cause": "memory", "evidence": "killed at or exited on the memory limit: control-api"}, {"cause": "errors", "evidence": "attempt exited 1; loadgen failure: lease acquire failed: HTTP -1"}]; left out of the rate decision (P5-7 AM3.5) |
| p5-7-cal-fit-platform-n2500-s1-t1 | calibration | memory | runner failed exit 1: loadgen the run ended before its measured window; 20000 reconnects; killed at or exited on the memory limit: gateway-a, gateway-b |
| p5-7-cal-fit-platform-n2500-s1-t2 | calibration | memory | runner failed exit 1: loadgen the run ended before its measured window; 24029 reconnects; killed at or exited on the memory limit: gateway-a, gateway-b |
| p5-7-cal-fit-platform-n2500-s2-t1 | calibration | held | held |
| p5-7-cal-fit-platform-n2500-s3-t1 | calibration | memory | runner failed exit 1: loadgen conn.csv: second 2749670 sum 1250 != sessions 2500; conn.csv: second 2749671 sum 0 != sessions 2500; conn.csv: second 2749672 sum 0 != sessions 2500; conn.csv: second 2749673 sum 0 != sessions 2500; conn.csv: second 2749674 sum 0 != sessions 2500; conn.csv: second 2749675 sum 0 != sessions 2500; conn.csv: second 2749676 sum 0 != sessions 2500; conn.csv: second 2749677 sum 1250 != sessions 2500; conn.csv: second 2749683 sum 1250 != sessions 2500; conn.csv: second 2749685 sum 0 != sessions 2500; conn.csv: second 2749686 sum 0 != sessions 2500; conn.csv: second 2749687 sum 0 != sessions 2500; conn.csv: second 2749688 sum 0 != sessions 2500; conn.csv: second 2749689 sum 0 != sessions 2500; conn.csv: second 2749690 sum 0 != sessions 2500; conn.csv: second 2749691 sum 0 != sessions 2500; conn.csv: second 2749692 sum 1250 != sessions 2500; conn.csv: second 2749697 sum 0 != sessions 2500; conn.csv: second 2749698 sum 0 != sessions 2500; conn.csv: second 2749699 sum 0 != sessions 2500; conn.csv: second 2749700 sum 0 != sessions 2500; conn.csv: second 2749701 sum 0 != sessions 2500; conn.csv: second 2749702 sum 0 != sessions 2500; conn.csv: second 2749703 sum 0 != sessions 2500; conn.csv: second 2749704 sum 0 != sessions 2500; conn.csv: second 2749710 sum 1250 != sessions 2500; conn.csv: second 2749711 sum 0 != sessions 2500; conn.csv: second 2749712 sum 0 != sessions 2500; conn.csv: second 2749713 sum 0 != sessions 2500; conn.csv: second 2749714 sum 0 != sessions 2500; conn.csv: second 2749715 sum 0 != sessions 2500; conn.csv: second 2749716 sum 0 != sessions 2500; conn.csv: second 2749717 sum 0 != sessions 2500; 15000 reconnects; killed at or exited on the memory limit: gateway-a, gateway-b |
| p5-7-cal-fit-platform-n2500-s4-t1 | calibration | held | held |
| p5-7-cal-fit-virtual-n2500-s0-t1 | calibration | memory | runner failed exit 1: loadgen the run ended before its measured window; 21277 reconnects; killed at or exited on the memory limit: control-api, gateway-a, gateway-b |
| p5-7-cal-fit-virtual-n2500-s1-t1 | calibration | held | held |
| p5-7-cal-fit-virtual-n2500-s1-t2 | calibration | held | held |
| p5-7-cal-fit-virtual-n2500-s2-t1 | calibration | held | held |
| p5-7-cal-fit-virtual-n2500-s2-t2 | calibration | held | held |
| p5-7-cal-fit-virtual-n2500-s3-t1 | calibration | held | held |
| p5-7-cal-p128-platform-t1 | calibration | pids | runner failed exit 1: loadgen loadgen exit 1; loadgen failure: devices did not become ONLINE; the run ended before its measured window; instrument_verdict not_reached; loadgen: devices did not become ONLINE; 308 reconnects |
| p5-7-cal-p128-virtual-t1 | calibration | held | held |
| p5-7-f0-p0-a | runs | valid |  |
| p5-7-f0-p0-b | runs | valid |  |
| p5-7-f0-p1-a | runs | valid |  |
| p5-7-f0-p1-b | runs | valid |  |
| p5-7-f0-p2-a | runs | valid |  |
| p5-7-f0-p2-b | runs | valid |  |
| p5-7-f0-p3-a | runs | valid |  |
| p5-7-f0-p3-b | runs | valid |  |
| p5-7-f0-p4-a | runs | valid |  |
| p5-7-f0-p4-b | runs | valid |  |
| p5-7-f100-p0-a | runs | valid |  |
| p5-7-f100-p0-b | runs | valid |  |
| p5-7-f100-p1-a | runs | valid |  |
| p5-7-f100-p1-b | runs | valid |  |
| p5-7-f100-p2-a | runs | valid |  |
| p5-7-f100-p2-b | runs | valid |  |
| p5-7-f100-p3-a | runs | valid |  |
| p5-7-f100-p3-b | runs | valid |  |
| p5-7-f100-p4-a | runs | valid |  |
| p5-7-f100-p4-b | runs | valid |  |
| p5-7-f1000-p0-a | runs | valid |  |
| p5-7-f1000-p0-b | runs | valid |  |
| p5-7-f1000-p1-a | runs | valid |  |
| p5-7-f1000-p1-b | runs | valid |  |
| p5-7-f1000-p2-a | runs | valid |  |
| p5-7-f1000-p2-b | runs | valid |  |
| p5-7-f1000-p3-a | runs | valid |  |
| p5-7-f1000-p3-b | runs | valid |  |
| p5-7-f1000-p4-a | runs | valid |  |
| p5-7-f1000-p4-b | runs | valid |  |
| p5-7-f2500-p0-a | runs | valid |  |
| p5-7-f2500-p0-b | runs | valid |  |
| p5-7-f2500-p1-a | runs | valid |  |
| p5-7-f2500-p1-b | runs | valid |  |
| p5-7-f2500-p2-a | runs | valid |  |
| p5-7-f2500-p2-b | runs | valid |  |
| p5-7-f2500-p3-a | runs | valid |  |
| p5-7-f2500-p3-b | runs | valid |  |
| p5-7-f2500-p4-a | runs | valid |  |
| p5-7-f2500-p4-b | runs | valid |  |
| p5-7-sw-t5-p0-a-s100 | runs | valid |  |
| p5-7-sw-t5-p0-a-s1000 | runs | failed | memory kill at a level the runner held: control-api (P5-7 AM3.4) |
| p5-7-sw-t5-p0-a-s2000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-sw-t5-p0-a-s250 | runs | valid |  |
| p5-7-sw-t5-p0-a-s3000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-sw-t5-p0-a-s500 | runs | valid |  |
| p5-7-sw-t5-p0-b-s100 | runs | valid |  |
| p5-7-sw-t5-p0-b-s1000 | runs | failed | attempt exited 1; summary is void: clock check; no steady ack latencies; steady errors {'grpc_UNAVAILABLE': 13000, 'http_422': 6000} |
| p5-7-sw-t5-p0-b-s250 | runs | valid |  |
| p5-7-sw-t5-p0-b-s500 | runs | valid |  |
| p5-7-sw-t5-p1-a-s100 | runs | valid |  |
| p5-7-sw-t5-p1-a-s250 | runs | valid |  |
| p5-7-sw-t5-p1-a-s500 | runs | failed | attempt exited 1 |
| p5-7-sw-t5-p1-b-s100 | runs | valid |  |
| p5-7-sw-t5-p1-b-s1000 | runs | failed | attempt exited 1; summary is void: clock check; no steady ack latencies; steady errors {'grpc_UNAVAILABLE': 12000, 'http_422': 6000} |
| p5-7-sw-t5-p1-b-s250 | runs | valid |  |
| p5-7-sw-t5-p1-b-s500 | runs | valid |  |
| p5-7-sw-t5-p2-a-s100 | runs | valid |  |
| p5-7-sw-t5-p2-a-s1000 | runs | valid |  |
| p5-7-sw-t5-p2-a-s2000 | runs | failed | attempt exited 1; steady ack p99 13287423 us is above 3000000 us; steady errors {'grpc_UNAVAILABLE': 622, 'grpc_UNKNOWN': 365, 'http_io': 1123} |
| p5-7-sw-t5-p2-a-s250 | runs | valid |  |
| p5-7-sw-t5-p2-a-s500 | runs | valid |  |
| p5-7-sw-t5-p2-b-s100 | runs | valid |  |
| p5-7-sw-t5-p2-b-s1000 | runs | failed | attempt exited 1; summary is void: clock check; no steady ack latencies; steady errors {'grpc_UNAVAILABLE': 13000, 'http_422': 6000} |
| p5-7-sw-t5-p2-b-s250 | runs | valid |  |
| p5-7-sw-t5-p2-b-s500 | runs | valid |  |
| p5-7-sw-t5-p3-a-s100 | runs | valid |  |
| p5-7-sw-t5-p3-a-s1000 | runs | valid |  |
| p5-7-sw-t5-p3-a-s2000 | runs | valid |  |
| p5-7-sw-t5-p3-a-s250 | runs | valid |  |
| p5-7-sw-t5-p3-a-s3000 | runs | failed | attempt exited 1; summary is void: clock check; no steady ack latencies; steady errors {'grpc_UNAVAILABLE': 29265, 'grpc_UNKNOWN': 30, 'http_io': 18000} |
| p5-7-sw-t5-p3-a-s500 | runs | valid |  |
| p5-7-sw-t5-p3-b-s100 | runs | valid |  |
| p5-7-sw-t5-p3-b-s1000 | runs | failed | attempt exited 1; summary is void: clock check; no steady ack latencies; steady errors {'grpc_UNAVAILABLE': 12000, 'http_422': 6000} |
| p5-7-sw-t5-p3-b-s250 | runs | valid |  |
| p5-7-sw-t5-p3-b-s500 | runs | valid |  |
| p5-7-sw-t5-p4-a-s100 | runs | valid |  |
| p5-7-sw-t5-p4-a-s1000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-sw-t5-p4-a-s250 | runs | valid |  |
| p5-7-sw-t5-p4-a-s500 | runs | failed | memory kill at a level the runner held: control-api (P5-7 AM3.4) |
| p5-7-sw-t5-p4-b-s100 | runs | valid |  |
| p5-7-sw-t5-p4-b-s1000 | runs | failed | attempt exited 1; summary is void: clock check; 445 steady timeouts; steady errors {'grpc_UNAVAILABLE': 13500, 'http_422': 5552, 'status_UNRESOLVED': 2} |
| p5-7-sw-t5-p4-b-s250 | runs | valid |  |
| p5-7-sw-t5-p4-b-s500 | runs | valid |  |
| p5-7-swaa-t5-p0-a-s100 | runs | valid |  |
| p5-7-swaa-t5-p0-a-s1000 | runs | valid |  |
| p5-7-swaa-t5-p0-a-s2000 | runs | valid |  |
| p5-7-swaa-t5-p0-a-s250 | runs | valid |  |
| p5-7-swaa-t5-p0-a-s3000 | runs | failed | steady ack p99 10027007 us is above 3000000 us; 17921 steady timeouts |
| p5-7-swaa-t5-p0-a-s500 | runs | valid |  |
| p5-7-swaa-t5-p0-b-s100 | runs | valid |  |
| p5-7-swaa-t5-p0-b-s1000 | runs | valid |  |
| p5-7-swaa-t5-p0-b-s2000 | runs | valid |  |
| p5-7-swaa-t5-p0-b-s250 | runs | valid |  |
| p5-7-swaa-t5-p0-b-s3000 | runs | failed | steady ack p99 10027007 us is above 3000000 us; 17506 steady timeouts |
| p5-7-swaa-t5-p0-b-s500 | runs | valid |  |
| p5-7-swaa-t5-p1-a-s100 | runs | valid |  |
| p5-7-swaa-t5-p1-a-s1000 | runs | failed | attempt exited 1; summary is void: clock check |
| p5-7-swaa-t5-p1-a-s250 | runs | valid |  |
| p5-7-swaa-t5-p1-a-s500 | runs | valid |  |
| p5-7-swaa-t5-p1-b-s100 | runs | valid |  |
| p5-7-swaa-t5-p1-b-s1000 | runs | valid |  |
| p5-7-swaa-t5-p1-b-s2000 | runs | valid |  |
| p5-7-swaa-t5-p1-b-s250 | runs | valid |  |
| p5-7-swaa-t5-p1-b-s3000 | runs | failed | steady ack p99 10035199 us is above 3000000 us; 17943 steady timeouts |
| p5-7-swaa-t5-p1-b-s500 | runs | valid |  |
| p5-7-swaa-t5-p2-a-s100 | runs | valid |  |
| p5-7-swaa-t5-p2-a-s1000 | runs | valid |  |
| p5-7-swaa-t5-p2-a-s2000 | runs | failed | attempt exited 1; loadgen failure: lease acquire failed: HTTP -1; no steady ack latencies |
| p5-7-swaa-t5-p2-a-s250 | runs | valid |  |
| p5-7-swaa-t5-p2-a-s500 | runs | valid |  |
| p5-7-swaa-t5-p2-b-s100 | runs | valid |  |
| p5-7-swaa-t5-p2-b-s1000 | runs | valid |  |
| p5-7-swaa-t5-p2-b-s2000 | runs | valid |  |
| p5-7-swaa-t5-p2-b-s250 | runs | valid |  |
| p5-7-swaa-t5-p2-b-s3000 | runs | failed | steady ack p99 10018815 us is above 3000000 us; 17985 steady timeouts |
| p5-7-swaa-t5-p2-b-s500 | runs | valid |  |
| p5-7-swaa-t5-p3-a-s100 | runs | valid |  |
| p5-7-swaa-t5-p3-a-s1000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-swaa-t5-p3-a-s2000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-swaa-t5-p3-a-s250 | runs | valid |  |
| p5-7-swaa-t5-p3-a-s500 | runs | failed | memory kill at a level the runner held: control-api (P5-7 AM3.4) |
| p5-7-swaa-t5-p3-b-s100 | runs | valid |  |
| p5-7-swaa-t5-p3-b-s1000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-swaa-t5-p3-b-s2000 | runs | after-break | run after the break: run after the sweep's stopping level; counts for nothing (P5-7 AM3.4) |
| p5-7-swaa-t5-p3-b-s250 | runs | valid |  |
| p5-7-swaa-t5-p3-b-s500 | runs | failed | memory kill at a level the runner held: control-api (P5-7 AM3.4) |
| p5-7-swaa-t5-p4-a-s100 | runs | valid |  |
| p5-7-swaa-t5-p4-a-s250 | runs | valid |  |
| p5-7-swaa-t5-p4-a-s500 | runs | failed | attempt exited 1; summary is void: clock check |
| p5-7-swaa-t5-p4-b-s100 | runs | valid |  |
| p5-7-swaa-t5-p4-b-s250 | runs | valid |  |
| p5-7-swaa-t5-p4-b-s500 | runs | failed | attempt exited 1; loadgen failure: lease acquire failed: HTTP -1; no steady ack latencies |
| p5-7-sw-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t2-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t3-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-sw-t4-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t2-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t3-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p0-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p0-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p1-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p1-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p2-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p2-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p3-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p3-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p4-a-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |
| p5-7-swaa-t4-p4-b-s100 | superseded | void | refused at setup in window s4 (parameters differs) before any service started: void, no pair's try (P5-7 AM5.4) |

## Held sessions

A median 500; B median 500; B − A 0; noise 1500; within noise.

## Fit

Gateway-memory slope B − A 137395.63303482585; noise 6042.31323383085; difference. Residuals are in results.json.
Control-api memory slope B − A -7809.29910447761; noise 8117.925572139303; within noise.

## Threads

Under load: JFR jdk.JavaThreadStatistics peak.
After the load: jvm_checks_after, the reading after the load.
Comparison level: 250.

## Conclusion

keep virtual threads
