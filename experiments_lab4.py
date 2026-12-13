"""Лабораторная работа № 4: диверсионный анализ и оценка надёжности МАС.

Проводит:
- прогон 8 фиксированных диверсионных сценариев (D1–D8) до и после включения защиты
  с сохранением образцов трасс выполнения в results/traces/;
- стохастическую серию byzantine_cnp (40 зёрен): 6 принтеров, число лживых f = 0..3;
- стохастическую серию crash_recovery (40 зёрен): отказ D на 15..180 мин;
- стохастическую серию storm_resilience (40 зёрен): комбинированный шторм атак
  при потере сообщений 0..30 % в режимах central и cnp до и после защиты.

    python experiments_lab4.py              # все серии (40 зёрен), results/lab4.json
    python experiments_lab4.py --seeds 10   # быстрая проверка
"""
import argparse
import json
import math
import os
import random
import statistics
import time

from mas.system import load_scenario, run_scenario

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "results")
TRACES = os.path.join(OUT, "traces")

PRINTER_TYPES = [
    {"volume": [220, 220, 250], "materials": ["PLA", "PETG"], "speed": 1.0},
    {"volume": [300, 300, 400], "materials": ["PLA", "ABS", "PETG"], "speed": 0.8},
    {"volume": [180, 180, 180], "materials": ["PLA"], "speed": 1.3},
]

METRICS = [
    "valid_in_time", "valid_done_rate", "J1_in_time", "J2_mean_flow",
    "J3_msgs_per_done", "J4_violations", "leaked_reserve", "unfinished",
    "messages", "security_blocked", "quarantines", "mttr", "escalations",
]


def ci95(xs):
    xs = [x for x in xs if not math.isinf(x)]
    if len(xs) < 2:
        return (xs[0] if xs else 0.0), 0.0
    return statistics.mean(xs), 1.96 * statistics.stdev(xs) / math.sqrt(len(xs))


def make_base_stream(seed, groups=2, n_orders_per_group=18, rate=1.4, delay=0.5, loss=0.0):
    rng = random.Random(4000 + seed)
    printers = []
    for g in range(groups):
        for t, spec in enumerate(PRINTER_TYPES):
            printers.append(dict(spec, id=f"P{g * 3 + t + 1}"))
    orders, t = [], 0.0
    lam = rate * groups / 60.0
    for i in range(n_orders_per_group * groups):
        t += rng.expovariate(lam)
        material = rng.choices(["PLA", "PETG", "ABS"], weights=[6, 2.5, 1.5])[0]
        big = rng.random() < 0.14
        size = [rng.randint(195, 285) if big else rng.randint(40, 165) for _ in range(3)]
        dur = rng.uniform(35, 140)
        orders.append({
            "id": f"q{i + 1:03d}", "t0": round(t, 2),
            "deadline": round(t + dur * rng.uniform(1.7, 3.2), 2),
            "size": size, "material": material,
            "mass": round(dur * 0.6, 1), "time": round(dur, 1),
            "cls": rng.choice(["study", "study", "research"]),
        })
    total = {k: sum(o["mass"] for o in orders if o["material"] == k) for k in ("PLA", "PETG", "ABS")}
    return {
        "seed": seed, "delay": delay, "loss": loss,
        "timeout_margin": 5 + 2 * delay, "cfp_timeout": 2 * delay + 2,
        "max_queries": 3, "operator_delay": 15, "poll_interval": 30,
        "failover_delay": 15.0,
        "printers": printers,
        "stock": {k: round(v + 600, 1) for k, v in total.items()},
        "orders": orders, "events": [],
        "horizon": orders[-1]["t0"] + 4500,
    }


def run_fixed():
    os.makedirs(TRACES, exist_ok=True)
    cases = [
        ("D1_false_msg",    "sabotage_d1_false_msg.json",    "cnp"),
        ("D2_rogue_goal",   "sabotage_d2_rogue_goal.json",   "central"),
        ("D3_authority",    "sabotage_d3_authority.json",    "central"),
        ("D4_cyclic",       "sabotage_d4_cyclic.json",       "central"),
        ("D5_conflict_cmd", "sabotage_d5_conflict_cmd.json", "central"),
        ("D6_outage",       "sabotage_d6_outage.json",       "central"),
        ("D7_payload",      "sabotage_d7_payload.json",      "central"),
        ("D8_combined_cent","sabotage_d8_combined.json",     "central"),
        ("D8_combined_cnp", "sabotage_d8_combined.json",     "cnp"),
    ]
    save_trace_for = {"D2_rogue_goal", "D4_cyclic", "D6_outage", "D7_payload"}
    out = {}
    for key, fname, mode in cases:
        sc = load_scenario(os.path.join(ROOT, "scenarios", fname))
        env_b, _, _, rb = run_scenario(sc, mode=mode, defense=False)
        env_a, _, _, ra = run_scenario(sc, mode=mode, defense=True)
        if key in save_trace_for:
            env_b.dump_trace(os.path.join(TRACES, f"{key.lower()}_before.jsonl"))
            env_a.dump_trace(os.path.join(TRACES, f"{key.lower()}_after.jsonl"))
        out[key] = {"mode": mode, "before": rb, "after": ra}
        print(f"  {key:17} ДО:    vJ1={rb['valid_in_time']:.2f} done={rb['valid_done_rate']:.2f} "
              f"J4={rb['J4_violations']:3d} unf={rb['unfinished']} leak={rb['leaked_reserve']:5.1f} msgs={rb['messages']:4d}")
        print(f"  {'':17} ПОСЛЕ: vJ1={ra['valid_in_time']:.2f} done={ra['valid_done_rate']:.2f} "
              f"J4={ra['J4_violations']:3d} unf={ra['unfinished']} leak={ra['leaked_reserve']:5.1f} msgs={ra['messages']:4d} "
              f"blk={ra['security_blocked']} quar={ra['quarantines']} mttr={ra['mttr']:.1f}")
    return out


def aggregate(runs, keys):
    agg = {"n": len(runs)}
    for k in keys:
        agg[k] = {m: ci95([r[k][m] for r in runs]) for m in METRICS}
    return agg


def series_byzantine(seeds):
    """6 принтеров, f = 0..3 византийских (лгут в PROPOSE и тормозят до 0.25x)."""
    keys = ["central_unprot", "cnp_unprot", "central_def", "cnp_def"]
    # кандидаты на компрометацию (выбираем разные типы, оставляя хотя бы 1 ABS-принтер P2 до f=3)
    order_liars = ["P3", "P6", "P4", "P1"]
    rows = []
    for f_cnt in (0, 1, 2, 3):
        runs = []
        for s in range(seeds):
            sc = make_base_stream(s, groups=2, n_orders_per_group=16, rate=1.3)
            for pid in order_liars[:f_cnt]:
                sc["events"].append({
                    "t": 0.0, "type": "lie_cfp", "printer": pid,
                    "claim_duration": 1.0, "actual_speed": 0.25,
                })
            rec = {}
            for k, mode, defn in (
                ("central_unprot", "central", False),
                ("cnp_unprot",     "cnp",     False),
                ("central_def",    "central", True),
                ("cnp_def",        "cnp",     True),
            ):
                _, _, _, r = run_scenario(sc, mode=mode, defense=defn)
                rec[k] = r
            runs.append(rec)
        agg = aggregate(runs, keys)
        agg["param"] = f_cnt
        rows.append(agg)
        print(f"  f={f_cnt}  J1 cnp_unprot={agg['cnp_unprot']['valid_in_time'][0]:.3f} "
              f"cnp_def={agg['cnp_def']['valid_in_time'][0]:.3f} "
              f"cent_unprot={agg['central_unprot']['valid_in_time'][0]:.3f} | "
              f"J2 cnp_unprot={agg['cnp_unprot']['J2_mean_flow'][0]:5.1f} "
              f"cnp_def={agg['cnp_def']['J2_mean_flow'][0]:5.1f} | "
              f"quar={agg['cnp_def']['quarantines'][0]:.1f}")
    return {"param": "byzantine_count", "rows": rows}


def series_crash(seeds):
    """Отказ центрального диспетчера D длительностью 15..180 мин до и после защиты."""
    keys = ["central_unprot", "cnp_unprot", "central_def", "cnp_def"]
    rows = []
    for dur in (15, 30, 60, 120, 180):
        runs = []
        for s in range(seeds):
            sc = make_base_stream(s, groups=1, n_orders_per_group=20, rate=1.4)
            sc["events"].append({"t": 120.0, "type": "d_crash", "duration": dur})
            rec = {}
            for k, mode, defn in (
                ("central_unprot", "central", False),
                ("cnp_unprot",     "cnp",     False),
                ("central_def",    "central", True),
                ("cnp_def",        "cnp",     True),
            ):
                _, _, _, r = run_scenario(sc, mode=mode, defense=defn)
                rec[k] = r
            runs.append(rec)
        agg = aggregate(runs, keys)
        agg["param"] = dur
        rows.append(agg)
        print(f"  dur={dur:3d}  done unprot={agg['central_unprot']['valid_done_rate'][0]:.3f} "
              f"def={agg['central_def']['valid_done_rate'][0]:.3f} | "
              f"J1 unprot={agg['central_unprot']['valid_in_time'][0]:.3f} "
              f"def={agg['central_def']['valid_in_time'][0]:.3f} | "
              f"leak unprot={agg['central_unprot']['leaked_reserve'][0]:5.1f} "
              f"def={agg['central_def']['leaked_reserve'][0]:4.1f} | "
              f"mttr={agg['central_def']['mttr'][0]:.1f}")
    return {"param": "crash_duration", "rows": rows}


def series_storm(seeds):
    """Комбинированный шторм атак + потери канала 0..30 %: central vs cnp до и после защиты."""
    keys = ["central_unprot", "cnp_unprot", "central_def", "cnp_def"]
    rows = []
    for loss in (0.0, 0.05, 0.10, 0.20, 0.30):
        runs = []
        for s in range(seeds):
            sc = make_base_stream(s, groups=1, n_orders_per_group=18, rate=1.3, loss=loss)
            # добавляем одну вредоносную заявку с отрицательной массой
            sc["orders"].append({
                "id": "bad_neg", "t0": 40.0, "deadline": 200.0,
                "size": [100, 80, 60], "material": "PLA", "mass": -200.0, "time": 60.0, "cls": "study",
            })
            sc["events"].extend([
                {"t": 0.0,   "type": "lie_cfp", "printer": "P3", "claim_duration": 1.0, "actual_speed": 0.35},
                {"t": 30.0,  "type": "spoof_reserve", "order": "storm_x", "printer": "P1", "material": "PLA", "mass": 180.0},
                {"t": 50.0,  "type": "fake_free", "printer": "P1", "interval": 25.0, "count": 4},
                {"t": 110.0, "type": "d_crash", "duration": 60.0},
            ])
            rec = {}
            for k, mode, defn in (
                ("central_unprot", "central", False),
                ("cnp_unprot",     "cnp",     False),
                ("central_def",    "central", True),
                ("cnp_def",        "cnp",     True),
            ):
                _, _, _, r = run_scenario(sc, mode=mode, defense=defn)
                rec[k] = r
            runs.append(rec)
        agg = aggregate(runs, keys)
        agg["param"] = loss
        rows.append(agg)
        print(f"  loss={loss:<4}  J4 c_u={agg['central_unprot']['J4_violations'][0]:5.1f} "
              f"n_u={agg['cnp_unprot']['J4_violations'][0]:5.1f} "
              f"c_d={agg['central_def']['J4_violations'][0]:.1f} n_d={agg['cnp_def']['J4_violations'][0]:.1f} | "
              f"done c_u={agg['central_unprot']['valid_done_rate'][0]:.3f} c_d={agg['central_def']['valid_done_rate'][0]:.3f} "
              f"n_d={agg['cnp_def']['valid_done_rate'][0]:.3f} | "
              f"leak c_u={agg['central_unprot']['leaked_reserve'][0]:5.1f} c_d={agg['central_def']['leaked_reserve'][0]:.1f}")
    return {"param": "loss", "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=40)
    ap.add_argument("--only", nargs="*", choices=["fixed", "byzantine", "crash", "storm"])
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    todo = args.only or ["fixed", "byzantine", "crash", "storm"]
    t0 = time.time()
    path = os.path.join(OUT, "lab4.json")
    data = {"seeds": args.seeds}
    if args.only and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = dict(json.load(f), seeds=args.seeds)

    for name in todo:
        print(f"\n== {name}")
        if name == "fixed":
            data["fixed"] = run_fixed()
        elif name == "byzantine":
            data["byzantine"] = series_byzantine(args.seeds)
        elif name == "crash":
            data["crash"] = series_crash(args.seeds)
        elif name == "storm":
            data["storm"] = series_storm(args.seeds)

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"\nготово за {time.time() - t0:.1f} с, результаты: {os.path.relpath(path, ROOT)}")


if __name__ == "__main__":
    main()
