"""Лабораторная работа № 3: экспериментальное сравнение механизмов переговоров,
арбитража, приоритезации и репутационных санкций при конфликте за ресурсы.

    python experiments_lab3.py              # все серии (40 зёрен), results/lab3.json
    python experiments_lab3.py --seeds 10   # быстрая проверка
    python experiments_lab3.py --only fixed scarcity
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

PRINTER_TYPES = [
    {"volume": [220, 220, 250], "materials": ["PLA", "PETG"], "speed": 1.0},
    {"volume": [300, 300, 400], "materials": ["PLA", "ABS", "PETG"], "speed": 0.8},
    {"volume": [180, 180, 180], "materials": ["PLA"], "speed": 1.3},
]

REGIMES = {
    "fifo":             dict(mode="central", policy="fifo",     conflict="none"),
    "deadline":         dict(mode="central", policy="deadline", conflict="none"),
    "arbiter_egal":     dict(mode="central", policy="fifo",     conflict="arbiter",     arbiter_rule="egalitarian", sanctions=True),
    "arbiter_nash":     dict(mode="central", policy="fifo",     conflict="arbiter",     arbiter_rule="nash",        sanctions=True),
    "negotiation":      dict(mode="central", policy="fifo",     conflict="negotiation", arbiter_rule="egalitarian", sanctions=True),
    "negotiation_nosanc": dict(mode="central", policy="fifo",   conflict="negotiation", arbiter_rule="egalitarian", sanctions=False),
}

METRICS = [
    "J1_in_time", "J2_mean_flow", "J3_msgs_per_done", "J4_violations",
    "egalitarian", "jain_fairness", "class_gap", "max_wait", "lateness",
    "messages", "neg_msgs", "conflicts", "neg_rounds", "neg_consensus",
    "neg_arbitrated", "sanctions_applied", "unfinished", "cnp_conflicts",
    "mean_coord_time", "mean_wait_assign",
]


def make_conflict_scenario(seed, n_orders=36, rate=1.8, stock_factor=0.55,
                           study_share=0.55, delay=0.5, loss=0.0,
                           egoist_study=False):
    """Генератор конфликтного потока с 3 классами и ограниченным запасом пластика.

    - study: массовые учебные заявки с большим запасом по сроку (2.4..4.2 * dur)
      и более крупной массой;
    - research: исследовательские заявки со сжатыми сроками (1.35..2.0 * dur);
    - diploma: дипломные заявки (чаще PETG/ABS и крупные габариты, сроки 1.45..2.2 * dur).

    Периодические пополнения каждые 90 мин моделируют дефицит (R1 + R2 > Rmax);
    после прихода всех заявок добавляется замыкающее пополнение, чтобы все
    заявки могли завершиться (корректное измерение J1, J2, max_wait и И4).
    """
    rng = random.Random(3000 + seed)
    printers = [dict(spec, id=f"P{i + 1}") for i, spec in enumerate(PRINTER_TYPES)]

    rem = 1.0 - study_share
    w_res = rem * 0.55
    w_dip = rem * 0.45
    classes = ["study", "research", "diploma"]
    weights = [study_share, w_res, w_dip]

    orders, t = [], 0.0
    lam = rate / 60.0
    for i in range(n_orders):
        # пачки по 2-3 близкие заявки возникают естественно при экспоненциальных интервалах
        t += rng.expovariate(lam)
        cls = rng.choices(classes, weights=weights)[0]
        if cls == "study":
            material = rng.choices(["PLA", "PETG", "ABS"], weights=[5.5, 3.5, 1.0])[0]
            dur = rng.uniform(55, 145)
            mult = rng.uniform(2.4, 4.2)
            mass = round(dur * 0.72, 1)
            big = rng.random() < 0.08
        elif cls == "research":
            material = rng.choices(["PLA", "PETG", "ABS"], weights=[4.0, 4.5, 1.5])[0]
            dur = rng.uniform(40, 110)
            mult = rng.uniform(1.35, 2.0)
            mass = round(dur * 0.55, 1)
            big = rng.random() < 0.12
        else:
            material = rng.choices(["PLA", "PETG", "ABS"], weights=[3.5, 4.0, 2.5])[0]
            dur = rng.uniform(50, 125)
            mult = rng.uniform(1.45, 2.2)
            mass = round(dur * 0.60, 1)
            big = rng.random() < 0.28

        size = [rng.randint(195, 285) if big else rng.randint(45, 165) for _ in range(3)]
        orders.append({
            "id": f"q{i + 1:03d}",
            "t0": round(t, 2),
            "deadline": round(t + dur * mult, 2),
            "size": size,
            "material": material,
            "mass": mass,
            "time": round(dur, 1),
            "cls": cls,
        })

    # гарантируем наличие хотя бы 2 заявок каждого класса для корректного расчёта эгалитарности
    present = {o["cls"] for o in orders}
    for idx, cls in enumerate(classes):
        if cls not in present:
            orders[idx]["cls"] = cls

    last_t0 = orders[-1]["t0"]
    period = 150.0
    n_periods = max(2, int(math.ceil(last_t0 / period)))

    totals = {k: sum(o["mass"] for o in orders if o["material"] == k) for k in ("PLA", "PETG", "ABS")}
    max_single = {k: max((o["mass"] for o in orders if o["material"] == k), default=0.0)
                  for k in ("PLA", "PETG", "ABS")}

    stock = {}
    events = []
    for k in ("PLA", "PETG", "ABS"):
        if totals[k] == 0:
            stock[k] = 200.0
            continue
        # объём пластика, поступающего за время основного потока заявок
        budget = totals[k] * stock_factor
        init_amt = min(budget, max(max_single[k] * 1.05, budget / (n_periods + 1)))
        stock[k] = round(init_amt, 1)
        delivered = stock[k]
        rem_budget = max(0.0, budget - delivered)
        if rem_budget > 0:
            step_amt = round(rem_budget / n_periods, 1)
            for step in range(1, n_periods + 1):
                ev_t = round(step * period, 1)
                events.append({"t": ev_t, "type": "replenish", "material": k, "mass": step_amt})
                delivered += step_amt
        # замыкающее пополнение после прихода заявок, чтобы закрыть хвост очереди
        if delivered < totals[k] + 50:
            events.append({
                "t": round(last_t0 + 240.0, 1),
                "type": "replenish", "material": k,
                "mass": round(totals[k] + 100 - delivered, 1),
            })

    events.sort(key=lambda e: e["t"])
    sc = {
        "seed": seed, "delay": delay, "loss": loss,
        "timeout_margin": 5 + 2 * delay, "cfp_timeout": 2 * delay + 2,
        "max_queries": 3, "operator_delay": 15, "poll_interval": 30,
        "printers": printers, "stock": stock, "orders": orders, "events": events,
        "horizon": last_t0 + 6000,
    }
    if egoist_study:
        sc["client_strategies"] = {"study": "egoistic", "research": "cooperative", "diploma": "cooperative"}
    return sc


def make_cnp_delay_scenario(seed, n_orders=40, rate=1.4, delay=0.5):
    """Точно тот же генератор, что в серии delay работы № 2, для прямого сравнения с ЛР2."""
    rng = random.Random(1000 + seed)
    printers = [dict(spec, id=f"P{i + 1}") for i, spec in enumerate(PRINTER_TYPES)]
    orders, t = [], 0.0
    lam = rate / 60.0
    for i in range(n_orders):
        t += rng.expovariate(lam)
        material = rng.choices(["PLA", "PETG", "ABS"], weights=[6, 2.5, 1.5])[0]
        big = rng.random() < 0.15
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
        "seed": seed, "delay": delay, "loss": 0.0,
        "timeout_margin": 5 + 2 * delay, "cfp_timeout": 2 * delay + 2,
        "max_queries": 3, "operator_delay": 15, "poll_interval": 30,
        "printers": printers,
        "stock": {k: v + 500 for k, v in total.items()},
        "orders": orders, "events": [],
        "horizon": orders[-1]["t0"] + 6000,
    }


def ci95(xs):
    xs = [x for x in xs if not math.isinf(x)]
    if len(xs) < 2:
        return (xs[0] if xs else 0.0), 0.0
    return statistics.mean(xs), 1.96 * statistics.stdev(xs) / math.sqrt(len(xs))


def run_regimes(sc, regime_names):
    out = {}
    for name in regime_names:
        kw = REGIMES[name]
        _, _, _, r = run_scenario(sc, **kw)
        # плоские поля для удобной агрегации по классам
        r["study_in_time"] = r["in_time_by_class"].get("study", 0.0)
        coop_vals = [v for c, v in r["in_time_by_class"].items() if c != "study"]
        r["coop_in_time"] = sum(coop_vals) / len(coop_vals) if coop_vals else 0.0
        r["rep_study"] = r["reputation_by_class"].get("study", 0.5)
        r["rep_coop"] = (
            statistics.mean([v for c, v in r["reputation_by_class"].items() if c != "study"])
            if any(c != "study" for c in r["reputation_by_class"]) else 0.5
        )
        out[name] = r
    return out


def aggregate(runs, regime_names, base="fifo", target="negotiation", extra_metrics=()):
    all_m = [*METRICS, *extra_metrics]
    agg = {"n": len(runs)}
    for name in regime_names:
        agg[name] = {m: ci95([r[name][m] for r in runs]) for m in all_m}
    if base in regime_names and target in regime_names:
        agg["diff"] = {m: ci95([r[target][m] - r[base][m] for r in runs]) for m in all_m}
        agg["target_better_J1"] = sum(r[target]["J1_in_time"] > r[base]["J1_in_time"] + 1e-9 for r in runs)
        agg["target_better_egal"] = sum(r[target]["egalitarian"] > r[base]["egalitarian"] + 1e-9 for r in runs)
    return agg


def run_fixed():
    res = {}
    cases = [
        ("shortage",        ["fifo", "deadline", "arbiter_egal", "arbiter_nash", "negotiation"]),
        ("conflict_burst",  ["fifo", "deadline", "arbiter_egal", "arbiter_nash", "negotiation"]),
        ("conflict_egoist", ["fifo", "negotiation_nosanc", "negotiation"]),
    ]
    for name, regs in cases:
        sc = load_scenario(os.path.join(ROOT, "scenarios", f"{name}.json"))
        res[name] = run_regimes(sc, regs)
        for reg in regs:
            r = res[name][reg]
            print(f"  {name:16} {reg:18} J1 {r['J1_in_time']:.2f}  egal {r['egalitarian']:.2f}  "
                  f"Jain {r['jain_fairness']:.3f}  gap {r['class_gap']:.2f}  "
                  f"J2 {r['J2_mean_flow']:5.1f}  сообщ {r['messages']:3d}  J4 {r['J4_violations']}")
    # отдельно: conflict_printer (seq vs parallel CNP)
    sc_p = load_scenario(os.path.join(ROOT, "scenarios", "conflict_printer.json"))
    res["conflict_printer"] = {}
    for tag, par in (("cnp_seq", False), ("cnp_par", True)):
        _, _, _, r = run_scenario(sc_p, mode="cnp", cnp_parallel=par)
        res["conflict_printer"][tag] = r
        print(f"  {'conflict_printer':16} {tag:18} J1 {r['J1_in_time']:.2f}  egal {r['egalitarian']:.2f}  "
              f"J2 {r['J2_mean_flow']:5.1f}  сообщ {r['messages']:3d}  конфл {r['cnp_conflicts']}  J4 {r['J4_violations']}")
    return res


def series_scarcity(seeds):
    regs = ["fifo", "deadline", "arbiter_egal", "arbiter_nash", "negotiation"]
    rows = []
    for sf in (0.45, 0.60, 0.75, 0.95, 1.30):
        runs = [run_regimes(make_conflict_scenario(s, stock_factor=sf), regs) for s in range(seeds)]
        agg = aggregate(runs, regs, base="fifo", target="negotiation")
        agg["param"] = sf
        rows.append(agg)
        f, dl, ae, an, ng = (agg[k] for k in regs)
        print(f"  stock={sf:<4}  J1 fifo={f['J1_in_time'][0]:.3f} edf={dl['J1_in_time'][0]:.3f} "
              f"egal={ae['J1_in_time'][0]:.3f} nash={an['J1_in_time'][0]:.3f} neg={ng['J1_in_time'][0]:.3f} | "
              f"min_cls fifo={f['egalitarian'][0]:.3f} edf={dl['egalitarian'][0]:.3f} neg={ng['egalitarian'][0]:.3f} | "
              f"Jain fifo={f['jain_fairness'][0]:.3f} neg={ng['jain_fairness'][0]:.3f} | J4={ng['J4_violations'][0]:.0f}")
    return {"param": "stock_factor", "rows": rows}


def series_imbalance(seeds):
    regs = ["fifo", "deadline", "arbiter_egal", "negotiation"]
    rows = []
    for sh in (0.40, 0.55, 0.70, 0.82):
        runs = [run_regimes(make_conflict_scenario(s, study_share=sh, stock_factor=0.60), regs)
                for s in range(seeds)]
        agg = aggregate(runs, regs, base="fifo", target="negotiation")
        agg["param"] = sh
        rows.append(agg)
        f, dl, ae, ng = (agg[k] for k in regs)
        print(f"  study={sh:<4}  egal fifo={f['egalitarian'][0]:.3f} edf={dl['egalitarian'][0]:.3f} "
              f"arb={ae['egalitarian'][0]:.3f} neg={ng['egalitarian'][0]:.3f} | "
              f"gap fifo={f['class_gap'][0]:.3f} neg={ng['class_gap'][0]:.3f} | "
              f"J1 fifo={f['J1_in_time'][0]:.3f} neg={ng['J1_in_time'][0]:.3f}")
    return {"param": "study_share", "rows": rows}


def series_egoist(seeds):
    regs = ["fifo", "negotiation_nosanc", "negotiation"]
    extra = ("study_in_time", "coop_in_time", "rep_study", "rep_coop")
    rows = []
    for rate in (1.2, 1.6, 2.0, 2.4):
        runs = [run_regimes(make_conflict_scenario(s, rate=rate, stock_factor=0.60, egoist_study=True), regs)
                for s in range(seeds)]
        agg = aggregate(runs, regs, base="negotiation_nosanc", target="negotiation", extra_metrics=extra)
        agg["param"] = rate
        rows.append(agg)
        ns, ws = agg["negotiation_nosanc"], agg["negotiation"]
        print(f"  egoist rate={rate:<4}  J1 noS={ns['J1_in_time'][0]:.3f} withS={ws['J1_in_time'][0]:.3f} | "
              f"egal noS={ns['egalitarian'][0]:.3f} withS={ws['egalitarian'][0]:.3f} | "
              f"coop noS={ns['coop_in_time'][0]:.3f} withS={ws['coop_in_time'][0]:.3f} | "
              f"E_study={ws['rep_study'][0]:.3f} sanc={ws['sanctions_applied'][0]:.1f}")
    return {"param": "rate", "rows": rows}


def series_cnp_parallel(seeds):
    regs = ["central", "cnp_seq", "cnp_par"]
    rows = []
    for d in (0.1, 0.5, 1.0, 2.0, 5.0):
        runs = []
        for s in range(seeds):
            sc = make_cnp_delay_scenario(s, delay=d)
            _, _, _, rc = run_scenario(sc, mode="central")
            _, _, _, rs = run_scenario(sc, mode="cnp", cnp_parallel=False)
            _, _, _, rp = run_scenario(sc, mode="cnp", cnp_parallel=True)
            runs.append({"central": rc, "cnp_seq": rs, "cnp_par": rp})
        agg = aggregate(runs, regs, base="cnp_seq", target="cnp_par")
        agg["param"] = d
        rows.append(agg)
        c, sq, pr = agg["central"], agg["cnp_seq"], agg["cnp_par"]
        print(f"  delay={d:<4}  J1 cent={c['J1_in_time'][0]:.3f} seq={sq['J1_in_time'][0]:.3f} par={pr['J1_in_time'][0]:.3f} | "
              f"J2 cent={c['J2_mean_flow'][0]:5.1f} seq={sq['J2_mean_flow'][0]:5.1f} par={pr['J2_mean_flow'][0]:5.1f} | "
              f"J3 seq={sq['J3_msgs_per_done'][0]:4.1f} par={pr['J3_msgs_per_done'][0]:4.1f} | "
              f"cnp_conf={pr['cnp_conflicts'][0]:.1f} J4={pr['J4_violations'][0]:.0f}")
    return {"param": "delay", "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=40)
    ap.add_argument("--only", nargs="*", choices=["fixed", "scarcity", "imbalance", "egoist", "cnp_parallel"])
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    todo = args.only or ["fixed", "scarcity", "imbalance", "egoist", "cnp_parallel"]
    t0 = time.time()
    path = os.path.join(OUT, "lab3.json")
    data = {"seeds": args.seeds}
    if args.only and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = dict(json.load(f), seeds=args.seeds)

    for name in todo:
        print(f"\n== {name}")
        if name == "fixed":
            data["fixed"] = run_fixed()
        elif name == "scarcity":
            data["scarcity"] = series_scarcity(args.seeds)
        elif name == "imbalance":
            data["imbalance"] = series_imbalance(args.seeds)
        elif name == "egoist":
            data["egoist"] = series_egoist(args.seeds)
        elif name == "cnp_parallel":
            data["cnp_parallel"] = series_cnp_parallel(args.seeds)

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"\nготово за {time.time() - t0:.1f} с, результаты: {os.path.relpath(path, ROOT)}")


if __name__ == "__main__":
    main()
