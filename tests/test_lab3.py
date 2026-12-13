import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mas.system import load_scenario, build, run_scenario  # noqa: E402
from mas.metrics import summary  # noqa: E402


def scenario(name):
    return load_scenario(os.path.join(ROOT, "scenarios", name))


class NegotiationShortageTest(unittest.TestCase):
    def test_shortage_before_vs_after_negotiation(self):
        sc = scenario("shortage.json")
        _, _, _, before = run_scenario(sc, policy="fifo", conflict="none")
        _, _, _, after = run_scenario(sc, policy="fifo", conflict="negotiation")

        self.assertAlmostEqual(before["J1_in_time"], 0.50)
        self.assertAlmostEqual(before["egalitarian"], 0.00)
        self.assertAlmostEqual(after["J1_in_time"], 1.00)
        self.assertAlmostEqual(after["egalitarian"], 1.00)
        self.assertAlmostEqual(after["jain_fairness"], 1.00)
        self.assertGreaterEqual(after["neg_consensus"], 1)
        self.assertEqual(after["J4_violations"], 0)
        self.assertEqual(after["unfinished"], 0)

    def test_shortage_nash_and_egalitarian_arbiters(self):
        sc = scenario("shortage.json")
        for rule in ("egalitarian", "nash"):
            _, _, _, res = run_scenario(sc, conflict="arbiter", arbiter_rule=rule)
            self.assertAlmostEqual(res["J1_in_time"], 1.00, msg=rule)
            self.assertAlmostEqual(res["egalitarian"], 1.00, msg=rule)
            self.assertEqual(res["J4_violations"], 0, msg=rule)


class ConflictBurstAndSanctionsTest(unittest.TestCase):
    def test_burst_improves_efficiency_and_fairness(self):
        sc = scenario("conflict_burst.json")
        _, _, _, fifo = run_scenario(sc, conflict="none")
        _, _, _, neg = run_scenario(sc, conflict="negotiation")

        self.assertGreater(neg["J1_in_time"], fifo["J1_in_time"])
        self.assertGreater(neg["egalitarian"], fifo["egalitarian"])
        self.assertGreater(neg["jain_fairness"], fifo["jain_fairness"])
        self.assertEqual(neg["J4_violations"], 0)
        self.assertEqual(neg["unfinished"], 0)

    def test_egoist_curbed_by_reputation_sanctions(self):
        sc = scenario("conflict_egoist.json")
        _, _, _, nosanc = run_scenario(sc, conflict="negotiation", sanctions=False)
        _, _, _, sanc = run_scenario(sc, conflict="negotiation", sanctions=True)

        # без санкций эгоист вытесняет кооперативные классы
        self.assertEqual(nosanc["sanctions_applied"], 0)
        self.assertLess(nosanc["egalitarian"], 0.5)
        # с санкциями репутация эгоиста падает, а справедливость и J1 резко растут
        self.assertGreater(sanc["sanctions_applied"], 0)
        self.assertLess(sanc["reputation_by_class"]["study"], 0.35)
        self.assertGreater(sanc["J1_in_time"], nosanc["J1_in_time"])
        self.assertGreater(sanc["egalitarian"], nosanc["egalitarian"])
        self.assertEqual(sanc["J4_violations"], 0)


class ParallelCnpAndLossTest(unittest.TestCase):
    def test_parallel_cnp_resolves_printer_conflicts_without_violations(self):
        sc = scenario("conflict_printer.json")
        _, _, _, seq = run_scenario(sc, mode="cnp", cnp_parallel=False)
        _, _, _, par = run_scenario(sc, mode="cnp", cnp_parallel=True)

        self.assertGreater(par["cnp_conflicts"], 0)
        self.assertGreaterEqual(par["J1_in_time"], seq["J1_in_time"])
        self.assertEqual(par["J4_violations"], 0)
        self.assertEqual(par["unfinished"], 0)

    def test_negotiation_and_parallel_cnp_under_packet_loss(self):
        for seed in range(8):
            sc = scenario("conflict_burst.json")
            sc["seed"] = seed
            env, d, m = build(sc, loss=0.15, conflict="negotiation")
            env.run(until=6000)
            res = summary(env, d, env.audit)
            self.assertEqual(res["J4_violations"], 0, ("neg", seed))
            self.assertEqual(res["unfinished"], 0, ("neg", seed))

            sc2 = scenario("conflict_printer.json")
            sc2["seed"] = seed
            env2, d2, m2 = build(sc2, mode="cnp", loss=0.15, cnp_parallel=True)
            env2.run(until=6000)
            res2 = summary(env2, d2, env2.audit)
            self.assertEqual(res2["J4_violations"], 0, ("par_cnp", seed))
            self.assertEqual(res2["unfinished"], 0, ("par_cnp", seed))


if __name__ == "__main__":
    unittest.main()
