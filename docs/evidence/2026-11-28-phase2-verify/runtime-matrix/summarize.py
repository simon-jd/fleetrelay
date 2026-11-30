"""Print summary.txt from the six archived runtime-matrix runs."""
import json
from pathlib import Path
import re

root = Path(__file__).resolve().parent
services = ("control-api", "dispatcher", "stream-gateway", "device-sim")
combinations = (("none", "go"), ("all", "all"), ("control-api", "ca"), ("dispatcher", "di"),
                ("stream-gateway", "gw"), ("device-sim", "ds"))
for combination, suffix in combinations:
    label = f"p2-10-{suffix}"
    folder = root / label
    result = json.loads((folder / "result.json").read_text())
    binaries = json.loads((folder / "binaries.json").read_text())
    log = (folder / "go-test.log").read_text().splitlines()
    passed = [line for line in log if re.fullmatch(r"--- PASS: TestRealServicesDeliverCommandToSimulator \([0-9.]+s\)", line)]
    if (result["combination"] != combination or not result["started"] or result["exit_code"] != 0
            or result["go_exit"] != 0 or len(passed) != 1 or "PASS" not in log):
        raise ValueError(f"{label}: incomplete or inconsistent test result")
    expected = {svc: "java" if combination in ("all", svc) else "go" for svc in services}
    if {svc: info["kind"] for svc, info in binaries.items()} != expected:
        raise ValueError(f"{label}: binary manifest differs from requested services")
    kinds = " ".join(f"{svc}={binaries[svc]['kind']}" for svc in services)
    print(f"java/scripts/runtime-matrix --java {combination} --label {label}", f"exit {result['exit_code']}",
          passed[0], kinds, sep="\t")
