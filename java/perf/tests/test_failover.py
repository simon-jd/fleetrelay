"""Failover timer computation over device_sessions and commands rows (no stack)."""
import os
import unittest

import scriptload

failover = scriptload.load("failover", os.path.join(scriptload.PERF, "failover.py"))
KILL = 1_700_000_000_000_000


def session(device, gateway, generation, started, ended=None):
    return {"device": device, "gateway": gateway, "generation": generation, "started_us": started,
            "ended_us": ended}


def ack(device, command, updated, gateway):
    return {"device": device, "command": command, "updated_us": updated, "gateway": gateway}


class FailoverTest(unittest.TestCase):
    def test_times_for_affected_devices_only(self):
        # Fails when a device whose session was on the surviving gateway counts as affected, a session or ack on
        # the killed gateway counts as recovery, or the times are not measured from the kill.
        sessions = [session("d1", "gateway-a", 1, KILL - 10_000_000),
                    session("d1", "gateway-a", 2, KILL + 500_000),  # cannot happen on a dead gateway; ignored
                    session("d1", "gateway-b", 3, KILL + 2_500_000),
                    session("d2", "gateway-a", 1, KILL - 5_000_000, KILL + 100),
                    session("d2", "gateway-b", 2, KILL + 1_200_000),
                    session("d3", "gateway-b", 1, KILL - 9_000_000),
                    session("d4", "gateway-a", 1, KILL - 9_000_000, KILL - 1)]
        acks = [ack("d1", "c-old", KILL - 1, "gateway-a"), ack("d1", "c-a", KILL + 100, "gateway-a"),
                ack("d1", "c1", KILL + 3_000_000, "gateway-b"), ack("d2", "c2", KILL + 1_500_000, "gateway-b"),
                ack("d3", "c3", KILL + 10, "gateway-b")]
        result = failover.failover_times(KILL, "gateway-a", sessions, acks, client_acks={"d1": KILL + 3_100_000})
        self.assertEqual(result["affected"], ["d1", "d2"])
        d1, d2 = result["devices"]
        self.assertEqual((d1["reconnect_ms"], d1["ack_ms"], d1["ack_command"], d1["client_ack_ms"]),
                         (2500.0, 3000.0, "c1", 3100.0))
        self.assertEqual((d2["reconnect_ms"], d2["ack_ms"]), (1200.0, 1500.0))
        self.assertTrue(result["complete"])
        self.assertEqual(result["reconnect_ms"]["max"], 2500.0)
        self.assertEqual(result["ack_ms"]["count"], 2)

    def test_incomplete_and_empty(self):
        # Fails when a device that never reconnected or never got an ack, or a kill that affected nobody, passes.
        sessions = [session("d1", "gateway-a", 1, KILL - 1), session("d2", "gateway-a", 1, KILL - 1),
                    session("d2", "gateway-b", 2, KILL + 1000)]
        result = failover.failover_times(KILL, "gateway-a", sessions, [ack("d2", "c", KILL + 2000, None)])
        self.assertEqual(result["incomplete"], ["d1", "d2"])
        self.assertFalse(result["complete"])
        self.assertFalse(failover.failover_times(KILL, "gateway-b", sessions, [])["complete"])

    def test_queries_and_parsing(self):
        # Fails when psql rows are misread (open sessions, missing gateway) or a malformed row passes.
        rows = failover.parse_sessions("d1|gateway-a|1|100|\nd1|gateway-b|2|200|300\n\n")
        self.assertEqual(rows[0]["ended_us"], None)
        self.assertEqual(rows[1]["ended_us"], 300)
        self.assertEqual(failover.parse_acks("d1|c1|500|")[0]["gateway"], None)
        with self.assertRaises(ValueError):
            failover.parse_sessions("d1|gateway-a|1|100")
        self.assertIn("to_timestamp(5 / 1000000.0)", failover.acks_query(5))
        self.assertIn("MAX(attempt)", failover.acks_query(5))
        self.assertIn("FROM device_sessions", failover.sessions_query())
        with self.assertRaises(ValueError):
            failover.acks_query("5; DROP TABLE commands")


if __name__ == "__main__":
    unittest.main()
