"""Лабораторная работа № 2: сравнение механизмов распределения заявок.

Сравниваются централизованная диспетчеризация по последним известным статусам
(central) и контрактная сеть (cnp). Оба механизма прогоняются на одних и тех же
сгенерированных потоках заявок и зёрнах генератора, поэтому разница в показателях
вызвана только механизмом.

    python experiments.py              # все серии, результаты в results/
    python experiments.py --seeds 10   # быстрая проверка
    python experiments.py --only load scale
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
MODES = ("central", "cnp")

# три типа принтеров из базового сценария работы № 1
PRINTER_TYPES = [
    {"volume": [220, 220, 250], "materials": ["PLA", "PETG"], "speed": 1.0},
    {"volume": [300, 300, 400], "materials": ["PLA", "ABS", "PETG"], "speed": 0.8},
    {"volume": [180, 180, 180], "materials": ["PLA"], "speed": 1.3},
]


def make_scenario(seed, n_orders=40, rate=1.4, groups=1, loss=0.0, delay=0.5,
                  speed_error=0.0):
    """Случайный поток заявок.

    rate - интенсивность поступления на одну группу из трёх принтеров, заявок в час;
    groups - число групп (3, 6, 12 ... принтеров); speed_error - относительное
    отклонение фактической скорости принтера от паспортной (её видит только P_i).
    """
    rng = random.Random(1000 + seed)
    printers = []
    for g in range(groups):
        for t, spec in enumerate(PRINTER_TYPES):
            p = dict(spec, id=f"P{g * 3 + t + 1}")
            if speed_error:
                p["actual_speed"] = round(spec["speed"] * rng.uniform(1 - speed_error, 1 + speed_error), 3)
            printers.append(p)

    orders, t = [], 0.0
    lam = rate * groups / 60.0          # заявок в минуту
    for i in range(n_orders * groups):
        t += rng.expovariate(lam)
        material = rng.choices(["PLA", "PETG", "ABS"], weights=[6, 2.5, 1.5])[0]
        big = rng.random() < 0.15       # крупные детали помещаются только в P2-подобные
        size = [rng.randint(190, 290) if big else rng.randint(30, 170) for _ in range(3)]
        dur = rng.uniform(30, 180)
        orders.append({
            "id": f"q{i + 1:03d}", "t0": round(t, 2),
            "deadline": round(t + dur * rng.uniform(1.6, 3.5), 2),
            "size": size, "material": material,
            "mass": round(dur * 0.6, 1), "time": round(dur, 1),
            "cls": rng.choice(["study", "study", "research"]),
        })
    total = {k: sum(o["mass"] for o in orders if o["material"] == k) for k in ("PLA", "PETG", "ABS")}
    return {
        "seed": seed, "delay": delay, "loss": loss, "timeout_margin": 5 + 2 * delay,
        "cfp_timeout": 2 * delay + 2, "max_queries": 3, "operator_delay": 15,
        "poll_interval": 30, "printers": printers,
        # запас с избытком: в работе № 2 исследуется назначение, а не дефицит материала
        "stock": {k: v + 500 for k, v in total.items()},
        "orders": orders, "events": [],
        "horizon": orders[-1]["t0"] + 6000,
    }


def run_pair(sc, policy="fifo"):
    out = {}
    for mode in MODES:
        _, _, _, r = run_scenario(sc, mode, policy)
        r.pop("in_time_by_class")
        out[mode] = r
    return out


def ci95(xs):
    xs = [x for x in xs if not math.isinf(x)]
    if len(xs) < 2:
        return (xs[0] if xs else 0.0), 0.0
    return statistics.mean(xs), 1.96 * statistics.stdev(xs) / math.sqrt(len(xs))


METRICS = ["J1_in_time", "J2_mean_flow", "J3_msgs_per_done", "J4_violations", "messages",
           "coord_msgs", "mean_coord_time", "mean_wait_assign", "assign_refused",
           "attempts", "cfp_empty", "unfinished", "escalations", "egalitarian", "lateness"]


def aggregate(runs):
    """runs - список {mode: summary}. Средние, 95 % ДИ и парные разности cnp - central."""
    agg = {}
    for mode in MODES:
        agg[mode] = {m: ci95([r[mode][m] for r in runs]) for m in METRICS}
        agg[mode]["orders"] = runs[0][mode]["orders"]
    agg["diff"] = {m: ci95([r["cnp"][m] - r["central"][m] for r in runs]) for m in METRICS}
    agg["cnp_better_J1"] = sum(r["cnp"]["J1_in_time"] > r["central"]["J1_in_time"] + 1e-9 for r in runs)
    agg["cnp_worse_J1"] = sum(r["cnp"]["J1_in_time"] < r["central"]["J1_in_time"] - 1e-9 for r in runs)
    agg["n"] = len(runs)
    return agg


def series(name, values, seeds, **fixed):
    key = {"load": "rate", "scale": "groups", "loss": "loss",
           "delay": "delay", "speed": "speed_error"}[name]
    rows = []
    for v in values:
        params = dict(fixed, **{key: v})
        runs = [run_pair(make_scenario(s, **params)) for s in range(seeds)]
        agg = aggregate(runs)
        agg["param"] = v
        rows.append(agg)
        c, n = agg["central"], agg["cnp"]
        print(f"  {key}={v:<5}  J1 {c['J1_in_time'][0]:.3f} / {n['J1_in_time'][0]:.3f}   "
              f"J2 {c['J2_mean_flow'][0]:6.1f} / {n['J2_mean_flow'][0]:6.1f}   "
              f"сообщ. на заявку {c['J3_msgs_per_done'][0]:5.1f} / {n['J3_msgs_per_done'][0]:5.1f}   "
              f"коорд. {c['mean_coord_time'][0]:.2f} / {n['mean_coord_time'][0]:.2f} мин   "
              f"отказов P {c['assign_refused'][0]:.2f} / {n['assign_refused'][0]:.2f}   "
              f"J4 {c['J4_violations'][0]:.0f}/{n['J4_violations'][0]:.0f}")
    return {"param": key, "fixed": fixed, "rows": rows}


def policy_series(seeds, rates=(1.4, 2.2)):
    """Дополнительно: порядок обслуживания очереди (по поступлению / по сроку)."""
    rows = []
    for rate in rates:
        for policy in ("fifo", "deadline"):
            runs = [run_pair(make_scenario(s, rate=rate), policy) for s in range(seeds)]
            agg = aggregate(runs)
            agg["param"] = [rate, policy]
            rows.append(agg)
            c, n = agg["central"], agg["cnp"]
            print(f"  rate={rate} {policy:8}  J1 {c['J1_in_time'][0]:.3f} / {n['J1_in_time'][0]:.3f}   "
                  f"J2 {c['J2_mean_flow'][0]:6.1f} / {n['J2_mean_flow'][0]:6.1f}   "
                  f"min по классам {c['egalitarian'][0]:.3f} / {n['egalitarian'][0]:.3f}")
    return {"param": "rate, policy", "rows": rows}


def fixed_scenarios():
    res = {}
    for name in ("base", "shortage", "faults"):
        sc = load_scenario(os.path.join(ROOT, "scenarios", f"{name}.json"))
        res[name] = run_pair(sc)
        for mode in MODES:
            r = res[name][mode]
            print(f"  {name:9} {mode:8} J1 {r['J1_in_time']:.2f}  J2 {r['J2_mean_flow']:6.1f}  "
                  f"сообщений {r['messages']:3d} (коорд. {r['coord_msgs']:2d})  "
                  f"t коорд. {r['mean_coord_time']:.2f}  J4 {r['J4_violations']}")
    return res


PLAN = {
    "load":  dict(values=[0.6, 1.0, 1.4, 1.8, 2.2, 2.6]),
    "scale": dict(values=[1, 2, 4, 8], n_orders=25),
    "loss":  dict(values=[0.0, 0.05, 0.1, 0.2, 0.3]),
    "delay": dict(values=[0.1, 0.5, 1.0, 2.0, 5.0]),
    # где у принтеров есть выбор (12 принтеров, умеренная загрузка), паспортная
    # скорость в каталоге D отличается от фактической
    "speed": dict(values=[0.0, 0.15, 0.3, 0.45], groups=4, n_orders=25, rate=1.0),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=40)
    ap.add_argument("--only", nargs="*", choices=["fixed", "policy", *PLAN])
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    todo = args.only or ["fixed", *PLAN, "policy"]
    t0 = time.time()
    data = {"seeds": args.seeds}
    path = os.path.join(OUT, "lab2.json")
    if args.only and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = dict(json.load(f), seeds=args.seeds)
    for name in todo:
        print(f"\n== {name}  (central / cnp)")
        if name == "fixed":
            data["fixed"] = fixed_scenarios()
        elif name == "policy":
            data["policy"] = policy_series(args.seeds)
        else:
            plan = dict(PLAN[name])
            data[name] = series(name, plan.pop("values"), args.seeds, **plan)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"\nготово за {time.time() - t0:.0f} с, результаты: {path}")


if __name__ == "__main__":
    main()
