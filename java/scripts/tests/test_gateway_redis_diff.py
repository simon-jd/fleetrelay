"""Comparator tests for gateway-redis-diff. They do not start Docker."""
import os
import unittest

import scriptload

diff = scriptload.script("gateway-redis-diff")


def line(conn, *argv):
    quoted = " ".join('"' + part.replace("\\", "\\\\").replace('"', '\\"') + '"' for part in argv)
    return f"1.0 [0 {conn}] {quoted}"


BASE_GO = [
    line("10", "SET", "relay:gateway:gateway-a:alive", "gateway-a:1:1000000000000000001", "EX", "3", "NX"),
    line("10", "XGROUP", "CREATE", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "0", "MKSTREAM"),
    line("10", "SET", "relay:presence:vacuum-floor-2", '{"generation":1}', "EX", "20"),
    line("10", "EVALSHA", diff.REFRESH_SHA, "1", "relay:presence:vacuum-floor-2", '{"generation":1}', "20000"),
    line("11", "XREADGROUP", "GROUP", "fleetrelay-delivery", "gateway-a", "COUNT", "32", "BLOCK", "2000", "STREAMS", "k", ">"),
    line("11", "XAUTOCLAIM", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "gateway-a", "3000", "0-0"),
    line("10", "PING"),
    line("12", "ECHO", "frj-step-1"),
    line("10", "MULTI"),
    line("10", "XACK", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "1-1"),
    line("10", "XDEL", "relay:gateway:gateway-a:commands", "1-1"),
    line("10", "EXEC"),
    line("10", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "*", "device_id", "vacuum-floor-2", "topic", "state", "payload", "fields:{key:\"k\"  value:{number_value:1}}"),
    line("10", "XADD", "relay:fleet:events", "MAXLEN", "~", "10000", "*", "kind", "device.alert", "device_id", "alert-device", "code", "brush", "detail", "stuck"),
    line("10", "EVALSHA", diff.DELETE_SHA, "1", "relay:presence:vacuum-floor-2", '{"generation":1}'),
]

BASE_JAVA = [
    line("20", "HELLO", "3"),
    line("20", "CLIENT", "SETINFO", "LIB-NAME", "lettuce"),
    line("20", "CLIENT", "SETNAME", "gateway"),
    line("20", "SELECT", "0"),
    line("20", "PING"),
    line("20", "SET", "relay:gateway:gateway-a:alive", "gateway-a:9:2000000000000000002", "NX", "EX", "3"),
    line("21", "XGROUP", "CREATE", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "0", "MKSTREAM"),
    line("20", "SET", "relay:presence:vacuum-floor-2", '{"generation":1}', "EX", "20"),
    line("20", "EVALSHA", diff.REFRESH_SHA, "1", "relay:presence:vacuum-floor-2", '{"generation":1}', "20000"),
    line("20", "EVALSHA", diff.REFRESH_SHA, "1", "relay:presence:vacuum-floor-2", '{"generation":1}', "20000"),
    line("21", "XREADGROUP", "GROUP", "fleetrelay-delivery", "gateway-a", "COUNT", "32", "BLOCK", "2000", "STREAMS", "k", ">"),
    line("21", "XREADGROUP", "GROUP", "fleetrelay-delivery", "gateway-a", "COUNT", "32", "BLOCK", "2000", "STREAMS", "k", ">"),
    line("21", "XAUTOCLAIM", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "gateway-a", "3000", "0-0"),
    line("20", "PING"),
    line("20", "PING"),
    line("22", "ECHO", "frj-step-1"),
    line("20", "MULTI"),
    line("20", "XACK", "relay:gateway:gateway-a:commands", "fleetrelay-delivery", "9-9"),
    line("20", "XDEL", "relay:gateway:gateway-a:commands", "9-9"),
    line("20", "EXEC"),
    line("20", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "topic", "state", "payload", "fields:{key:\"k\" value:{number_value:1}}", "device_id", "vacuum-floor-2"),
    line("20", "XADD", "relay:fleet:events", "MAXLEN", "~", "10000", "detail", "stuck", "code", "brush", "device_id", "alert-device", "kind", "device.alert"),
    line("20", "EVALSHA", diff.DELETE_SHA, "1", "relay:presence:vacuum-floor-2", '{"generation":1}'),
]


class GatewayRedisDiffTest(unittest.TestCase):
    def test_allowed_differences_match(self):
        self.assertEqual(diff.compare(BASE_GO, BASE_JAVA), [])

    def test_xgroup_subcommand_case_matches(self):
        go = [row.replace('"CREATE"', '"create"').replace('"MKSTREAM"', '"mkstream"') for row in BASE_GO]
        self.assertEqual(diff.compare(go, BASE_JAVA), [])

    def test_rejects_px_3000(self):
        java = [row.replace('"EX" "3"', '"PX" "3000"') for row in BASE_JAVA]
        problems = diff.compare(BASE_GO, java)
        self.assertTrue(problems)

    def test_rejects_xack_outside_multi(self):
        java = [row for row in BASE_JAVA if '"MULTI"' not in row and '"EXEC"' not in row]
        problems = diff.compare(BASE_GO, java)
        self.assertTrue(any("MULTI/XACK/XDEL/EXEC" in problem for problem in problems))

    def test_rejects_missing_xdel(self):
        java = [row for row in BASE_JAVA if '"XDEL"' not in row]
        problems = diff.compare(BASE_GO, java)
        self.assertTrue(problems)

    def test_rejects_xadd_field_value(self):
        java = [row.replace("stuck", "loose") for row in BASE_JAVA]
        problems = diff.compare(BASE_GO, java)
        self.assertTrue(problems)

    def test_rejects_prototext_number_spelling(self):
        java = [row.replace("number_value:1", "number_value:1.0") for row in BASE_JAVA]
        problems = diff.compare(BASE_GO, java)
        self.assertTrue(problems)

    def test_block_and_count_order_matches(self):
        java = [row.replace('"COUNT" "32" "BLOCK" "2000"', '"BLOCK" "2000" "COUNT" "32"') for row in BASE_JAVA]
        self.assertEqual(diff.compare(BASE_GO, java), [])

    def test_rejects_xreadgroup_block_1(self):
        java = [row.replace('"BLOCK" "2000"', '"BLOCK" "1"') for row in BASE_JAVA]
        self.assertTrue(diff.compare(BASE_GO, java))

    def test_rejects_xautoclaim_min_idle_0(self):
        java = [row.replace('"3000" "0-0"', '"0" "0-0"') for row in BASE_JAVA]
        self.assertTrue(diff.compare(BASE_GO, java))

    def test_rejects_activate_ping_only(self):
        java = []
        seen = 0
        for row in BASE_JAVA:
            if row == line("20", "PING"):
                seen += 1
                if seen == 1:
                    java.append(row)
                continue
            java.append(row)
        self.assertGreater(seen, 1)
        self.assertTrue(diff.compare(BASE_GO, java))

    def test_battery_tick_count_may_differ(self):
        payload = 'fields:{key:"battery_percent" value:{number_value:87}} fields:{key:"state" value:{string_value:"IDLE"}}'
        later = payload.replace("number_value:87", "number_value:86.9")
        java_payload = 'fields:{key:"battery_percent"  value:{number_value:87.0}} fields:{key:"state" value:{string_value:"IDLE"}}'
        go = BASE_GO + [line("10", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "*", "device_id", "vacuum-floor-2", "topic", "state", "payload", payload)]
        java = BASE_JAVA + [
            line("20", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "*", "payload", payload, "topic", "state", "device_id", "vacuum-floor-2"),
            line("20", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "*", "payload", later, "topic", "state", "device_id", "vacuum-floor-2"),
        ]
        self.assertEqual(diff.compare(go, java), [])
        spelled = BASE_JAVA + [line("20", "XADD", "relay:telemetry", "MAXLEN", "~", "10000", "*", "payload", java_payload, "topic", "state", "device_id", "vacuum-floor-2")]
        self.assertTrue(diff.compare(go, spelled))


ALIVE_REFRESH = line("10", "EVALSHA", diff.REFRESH_SHA, "1", "relay:gateway:gateway-a:alive", "gateway-a:1:1000000000000000001", "3000")
ALIVE_DELETE = line("10", "EVALSHA", diff.DELETE_SHA, "1", "relay:gateway:gateway-a:alive", "gateway-a:1:1000000000000000001")


class VacuityTest(unittest.TestCase):
    """A3 non-vacuity. A missing anchor fails the run even when both sides lack it, so compare() alone passes."""

    def assert_missing(self, lines, name):
        problems = diff.vacuity(lines, "go")
        self.assertIn(f"go missing {name}", problems)

    def test_base_traces_have_every_anchor(self):
        self.assertEqual(diff.vacuity(BASE_GO, "go"), [])
        self.assertEqual(diff.vacuity(BASE_JAVA, "java"), [])

    def test_each_missing_anchor_is_reported(self):
        cases = {
            "SET alive EX 3 NX": lambda row: ':alive"' in row and '"SET"' in row,
            "XGROUP CREATE 0 MKSTREAM": lambda row: '"XGROUP"' in row,
            "SET presence EX 20": lambda row: '"SET" "relay:presence:' in row,
            "presence refresh": lambda row: diff.REFRESH_SHA in row,
            "MULTI XACK XDEL EXEC": lambda row: '"XDEL"' in row,
            "telemetry XADD": lambda row: "relay:telemetry" in row,
            "alert XADD": lambda row: "device.alert" in row,
            "presence delete": lambda row: diff.DELETE_SHA in row,
        }
        for name, drop in cases.items():
            with self.subTest(anchor=name):
                go = [row for row in BASE_GO if not drop(row)]
                self.assertLess(len(go), len(BASE_GO))
                self.assertEqual(diff.compare(go, go), [])
                self.assert_missing(go, name)

    def test_alive_noise_does_not_stand_in_for_the_claim(self):
        # EXEC contains EX, the refresh script carries NX, the alive refresh carries the alive key, and the
        # handshake HELLO carries "3". A substring check passes on this trace; the parsed anchor does not.
        go = [line("10", "HELLO", "3")] + [row for row in BASE_GO if not (':alive"' in row and '"SET"' in row)]
        go += [ALIVE_REFRESH, line("10", "EVAL", diff.REFRESH, "1", "relay:gateway:gateway-a:alive", "x", "3000")]
        self.assert_missing(go, "SET alive EX 3 NX")

    def test_alive_claim_with_px_is_not_the_anchor(self):
        go = [row.replace('"EX" "3"', '"PX" "3000"') for row in BASE_GO]
        self.assert_missing(go, "SET alive EX 3 NX")

    def test_alive_refresh_is_not_the_presence_refresh(self):
        go = [row for row in BASE_GO if diff.REFRESH_SHA not in row] + [ALIVE_REFRESH]
        self.assert_missing(go, "presence refresh")

    def test_alive_delete_is_not_the_presence_delete(self):
        go = [row for row in BASE_GO if diff.DELETE_SHA not in row] + [ALIVE_DELETE]
        self.assert_missing(go, "presence delete")

    def test_xack_and_xdel_outside_multi_are_not_the_anchor(self):
        go = [row for row in BASE_GO if '"MULTI"' not in row and '"EXEC"' not in row]
        self.assert_missing(go, "MULTI XACK XDEL EXEC")


if __name__ == "__main__":
    unittest.main()
