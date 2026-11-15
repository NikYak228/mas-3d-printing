"""Запуск модели МАС управления 3D-печатью.

    python run.py scenarios/base.json
    python run.py scenarios/base.json --mode cnp
    python run.py scenarios/shortage.json --policy deadline -v
    python run.py scenarios/faults.json --trace trace.jsonl
"""
import argparse

from mas.system import load_scenario, run_scenario


def fmt(x):
    return "-" if x is None else f"{x:.1f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario")
    ap.add_argument("--mode", choices=["central", "cnp"], default="central",
                    help="central - диспетчеризация по последним статусам, cnp - контрактная сеть")
    ap.add_argument("--policy", choices=["fifo", "deadline"], default="fifo",
                    help="порядок обслуживания очереди")
    ap.add_argument("--trace", help="куда сохранить журнал (jsonl)")
    ap.add_argument("-v", "--verbose", action="store_true", help="печатать сообщения по ходу")
    args = ap.parse_args()

    sc = load_scenario(args.scenario)
    env, d, m, res = run_scenario(sc, args.mode, args.policy, verbose=args.verbose)

    print(f"\nСценарий: {args.scenario}   режим: {args.mode}   очередь: {args.policy}\n")
    print(f"{'заявка':8} {'класс':8} {'принтер':8} {'старт':>7} {'конец':>7} {'срок':>6}  статус")
    for oid, o in d.orders.items():
        i = d.info[oid]
        late = " (просрочка)" if i.status == "done" and i.finish > o.deadline else ""
        reason = f" - {i.reason}" if i.reason else ""
        print(f"{oid:8} {o.cls:8} {i.printer or '-':8} {fmt(i.start):>7} {fmt(i.finish):>7} "
              f"{o.deadline:>6.0f}  {i.status}{late}{reason}")

    print("\nЗапас:", ", ".join(f"{k}: свободно {m.free[k]:.0f}, списано {m.used[k]:.0f}" for k in m.free))
    print(f"\nJ1 доля в срок        {res['J1_in_time']:.2f}")
    print(f"J2 среднее время, мин {res['J2_mean_flow']:.1f}")
    print(f"J3 сообщений на заявку {res['J3_msgs_per_done']:.1f}   (всего {res['messages']}, отброшено {res['dropped']})")
    print(f"J4 нарушений          {res['J4_violations']}")
    print("доля в срок по классам:", ", ".join(f"{c} {v:.2f}" for c, v in res["in_time_by_class"].items()),
          f"  min = {res['egalitarian']:.2f}")
    if res["escalations"]:
        print("эскалаций оператору:", res["escalations"])
    if res["unfinished"]:
        print("незавершённых заявок:", res["unfinished"])

    if args.trace:
        env.dump_trace(args.trace)
        print("журнал:", args.trace)


if __name__ == "__main__":
    main()
