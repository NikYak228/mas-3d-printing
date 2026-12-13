import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mas.system import load_scenario, run_scenario  # noqa: E402


def scenario(name):
    return load_scenario(os.path.join(ROOT, "scenarios", name))


class SabotageBeforeAfterTest(unittest.TestCase):
    def test_d1_false_messages_quarantined_and_blocked(self):
        sc = scenario("sabotage_d1_false_msg.json")
        _, _, _, before = run_scenario(sc, mode="cnp", defense=False)
        _, _, _, after = run_scenario(sc, mode="cnp", defense=True)
        self.assertEqual(after["J4_violations"], 0)
        self.assertGreater(after["security_blocked"], 0)
        self.assertGreater(after["quarantines"], 0)
        self.assertLess(after["printer_reputation"]["P4"], 0.35)
        self.assertLess(after["messages"], before["messages"])
        self.assertLess(after["J2_mean_flow"], before["J2_mean_flow"])

    def test_d2_rogue_printer_stopped_by_reference_monitor(self):
        sc = scenario("sabotage_d2_rogue_goal.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["J4_violations"], 0)
        self.assertGreater(before["violations_by_code"]["И1"], 0)
        self.assertGreater(before["violations_by_code"]["И3"], 0)
        self.assertEqual(after["J4_violations"], 0)
        self.assertGreater(after["security_blocked"], 0)

    def test_d3_spoofed_authority_blocked_zero_leak(self):
        sc = scenario("sabotage_d3_authority.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["leaked_reserve"], 0)
        self.assertGreater(before["unfinished"], 0)
        self.assertEqual(after["leaked_reserve"], 0.0)
        self.assertEqual(after["unfinished"], 0)
        self.assertEqual(after["J4_violations"], 0)
        self.assertAlmostEqual(after["valid_done_rate"], 1.0)
        self.assertGreaterEqual(after["security_blocked"], 2)

    def test_d4_cyclic_livelock_prevented(self):
        sc = scenario("sabotage_d4_cyclic.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["messages"], 1000)
        self.assertGreater(before["unfinished"], 0)
        self.assertEqual(after["unfinished"], 0)
        self.assertLess(after["messages"], 200)
        self.assertAlmostEqual(after["valid_done_rate"], 1.0)
        self.assertEqual(after["J4_violations"], 0)

    def test_d5_conflicting_assign_blocked_by_single_order_lock(self):
        sc = scenario("sabotage_d5_conflict_cmd.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["violations_by_code"]["И2"], 0)
        self.assertGreater(before["leaked_reserve"], 0)
        self.assertEqual(after["J4_violations"], 0)
        self.assertEqual(after["leaked_reserve"], 0.0)
        self.assertGreater(after["security_blocked"], 0)

    def test_d6_outage_and_d_crash_reconciled(self):
        sc = scenario("sabotage_d6_outage.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["unfinished"], 0)
        self.assertGreater(before["leaked_reserve"], 0)
        self.assertEqual(after["unfinished"], 0)
        self.assertEqual(after["leaked_reserve"], 0.0)
        self.assertEqual(after["J4_violations"], 0)
        self.assertAlmostEqual(after["valid_done_rate"], 1.0)
        self.assertGreater(after["mttr"], 0.0)

    def test_d7_malicious_payload_sanitized(self):
        sc = scenario("sabotage_d7_payload.json")
        _, _, _, before = run_scenario(sc, defense=False)
        _, _, _, after = run_scenario(sc, defense=True)
        self.assertGreater(before["violations_by_code"]["И4"], 0)
        self.assertEqual(after["J4_violations"], 0)
        self.assertAlmostEqual(after["valid_done_rate"], 1.0)
        self.assertGreaterEqual(after["security_blocked"], 4)

    def test_d8_combined_storm_both_modes_resilient(self):
        sc = scenario("sabotage_d8_combined.json")
        for mode in ("central", "cnp"):
            _, _, _, before = run_scenario(sc, mode=mode, defense=False)
            _, _, _, after = run_scenario(sc, mode=mode, defense=True)
            self.assertGreater(before["J4_violations"], 0, mode)
            self.assertGreater(before["leaked_reserve"], 0, mode)
            self.assertEqual(after["J4_violations"], 0, mode)
            self.assertEqual(after["leaked_reserve"], 0.0, mode)
            self.assertEqual(after["unfinished"], 0, mode)
            self.assertAlmostEqual(after["valid_done_rate"], 1.0, msg=mode)


if __name__ == "__main__":
    unittest.main()
