import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mas.system import load_scenario, build, run_scenario  # noqa: E402
from mas.metrics import summary  # noqa: E402


def scenario(name):
    return load_scenario(os.path.join(ROOT, "scenarios", name))


class BaseScenarioTest(unittest.TestCase):
    def test_all_orders_closed_without_violations(self):
        for mode in ("central", "cnp"):
            env, d, m, res = run_scenario(scenario("base.json"), mode)
            self.assertEqual(res["J4_violations"], 0, mode)
            self.assertEqual(res["unfinished"], 0, mode)

    def test_material_balance(self):
        env, d, m, _ = run_scenario(scenario("base.json"))
        for k in m.initial:
            self.assertAlmostEqual(m.initial[k] + m.replenished[k], m.free[k] + m.res[k] + m.used[k])
            self.assertEqual(m.res[k], 0)

    def test_incompatible_order_rejected(self):
        sc = scenario("base.json")
        sc["orders"] = [{"id": "big", "t0": 0, "deadline": 100, "size": [500, 500, 500],
                         "material": "PLA", "mass": 10, "time": 10}]
        env, d, m, res = run_scenario(sc)
        self.assertEqual(d.info["big"].status, "rejected")


class ShortageTest(unittest.TestCase):
    def test_second_order_waits_for_replenish(self):
        env, d, m, _ = run_scenario(scenario("shortage.json"))
        self.assertEqual(d.info["a1"].status, "done")
        self.assertGreaterEqual(d.info["a2"].start, 60)

    def test_policy_after_replenish(self):
        # пластика нет совсем, обе заявки копятся в очереди до пополнения на 100 г
        sc = scenario("shortage.json")
        sc["stock"]["PETG"] = 0
        sc["events"] = [{"t": 60, "type": "replenish", "material": "PETG", "mass": 100}]
        def first_reserved(policy):
            _, _, m, _ = run_scenario(sc, policy=policy)
            return next(rec[2] for rec in m.journal if rec[1] == "reserve")

        self.assertEqual(first_reserved("fifo"), "R-a1-1")
        self.assertEqual(first_reserved("deadline"), "R-a2-1")   # у a2 срок раньше


class FaultsTest(unittest.TestCase):
    def test_silent_printer_escalated(self):
        env, d, m, res = run_scenario(scenario("faults.json"))
        self.assertEqual(res["escalations"], 1)
        self.assertEqual(res["J4_violations"], 0)
        self.assertEqual(d.info["q01"].status, "done")   # оператор подтвердил печать

    def test_slow_printer_not_escalated(self):
        # фактическая скорость вдвое ниже паспортной: печать идёт дольше оценки D,
        # но принтер отвечает на запросы, поэтому эскалации быть не должно
        sc = scenario("base.json")
        for p in sc["printers"]:
            p["actual_speed"] = p["speed"] / 2
        env, d, m, res = run_scenario(sc, until=6000)
        self.assertEqual(res["escalations"], 0)
        self.assertEqual(res["unfinished"], 0)
        self.assertEqual(res["J4_violations"], 0)

    def test_lossy_channel_keeps_invariants(self):
        for name in ("base.json", "faults.json", "shortage.json"):
            for seed in range(10):
                sc = scenario(name)
                sc["seed"] = seed
                env, d, m = build(sc, loss=0.2)
                env.run(until=8000)
                res = summary(env, d, env.audit)
                self.assertEqual(res["J4_violations"], 0, (name, seed))
                self.assertEqual(res["unfinished"], 0, (name, seed))


if __name__ == "__main__":
    unittest.main()
