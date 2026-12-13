"""Запуск модели МАС управления 3D-печатью.

    python run.py scenarios/base.json
    python run.py scenarios/base.json --mode cnp
    python run.py scenarios/shortage.json --conflict negotiation -v
    python run.py scenarios/sabotage_d1_false_msg.json --mode cnp
    python run.py scenarios/sabotage_d1_false_msg.json --mode cnp --defense -v
    python run.py scenarios/sabotage_d6_outage.json --defense --trace trace.jsonl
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
    ap.add_argument("--conflict", choices=["none", "arbiter", "negotiation"], default="none",
                    help="механизм разрешения конфликтов (работа № 3)")
    ap.add_argument("--arbiter", choices=["egalitarian", "nash"], default="egalitarian",
                    help="правило арбитража при конфликте / тупике переговоров")
    ap.add_argument("--no-sanctions", action="store_true",
                    help="отключить репутационные санкции и верификацию заявок в переговорах")
    ap.add_argument("--conflict-window", type=float, default=None,
                    help="окно сбора конкурирующих заявок, мин")
    ap.add_argument("--cnp-parallel", action="store_true",
                    help="параллельные раунды CNP с арбитражем конфликтов за принтер")
    ap.add_argument("--defense", action="store_true",
                    help="включить защитные ограничения и протокол восстановления (работа № 4)")
    ap.add_argument("--trace", help="куда сохранить журнал (jsonl)")
    ap.add_argument("-v", "--verbose", action="store_true", help="печатать сообщения по ходу")
    args = ap.parse_args()

    sc = load_scenario(args.scenario)
    env, d, m, res = run_scenario(
        sc, args.mode, args.policy, verbose=args.verbose,
        conflict=args.conflict, arbiter_rule=args.arbiter,
        sanctions=not args.no_sanctions,
        conflict_window=args.conflict_window,
        cnp_parallel=args.cnp_parallel,
        defense=args.defense,
    )

    print(f"\nСценарий: {args.scenario}   режим: {args.mode}   очередь: {args.policy}   "
          f"конфликт: {args.conflict}   защита: {'ВКЛ' if args.defense else 'ВЫКЛ'}")
    if args.cnp_parallel:
        print("Параллельный CNP с арбитражем: включён")
    print()
    print(f"{'заявка':8} {'класс':10} {'принтер':8} {'старт':>7} {'конец':>7} {'срок':>6}  статус")
    for oid, o in d.orders.items():
        i = d.info[oid]
        late = " (просрочка)" if i.status == "done" and i.finish > o.deadline else ""
        reason = f" - {i.reason}" if i.reason else ""
        print(f"{oid:8} {o.cls:10} {i.printer or '-':8} {fmt(i.start):>7} {fmt(i.finish):>7} "
              f"{o.deadline:>6.0f}  {i.status}{late}{reason}")

    print("\nЗапас:", ", ".join(
        f"{k}: свободно {m.free[k]:.0f}, резерв {m.res[k]:.0f}, списано {m.used[k]:.0f}" for k in m.free
    ))
    print(f"\nJ1 доля в срок        {res['J1_in_time']:.2f}  (по валидным: {res['valid_in_time']:.2f})")
    print(f"J2 среднее время, мин {res['J2_mean_flow']:.1f}")
    print(f"J3 сообщений на заявку {res['J3_msgs_per_done']:.1f}   (всего {res['messages']}, отброшено {res['dropped']})")
    print(f"J4 нарушений          {res['J4_violations']}   {res['violations_by_code']}")
    print("доля в срок по классам:", ", ".join(f"{c} {v:.2f}" for c, v in res["in_time_by_class"].items()),
          f"  min = {res['egalitarian']:.2f}   Jain = {res['jain_fairness']:.3f}")
    if res["leaked_reserve"]:
        print(f"утечка резерва, г:    {res['leaked_reserve']:.1f}")
    if res["security_blocked"] or res["quarantines"] or res["mttr"]:
        print(f"защита: заблокировано атак {res['security_blocked']}, карантинов {res['quarantines']}, "
              f"MTTR {res['mttr']:.1f} мин")
    if res["printer_reputation"]:
        print("доверие принтерам:", ", ".join(f"{p}={v:.3f}" for p, v in res["printer_reputation"].items()))
    if res["conflicts"]:
        print(f"конфликтов: {res['conflicts']}  (консенсус {res['neg_consensus']}, "
              f"арбитраж {res['neg_arbitrated']}, раундов {res['neg_rounds']}, санкций {res['sanctions_applied']})")
    if res["escalations"]:
        print("эскалаций оператору:", res["escalations"])
    if res["unfinished"]:
        print("незавершённых заявок:", res["unfinished"])

    if args.trace:
        env.dump_trace(args.trace)
        print("журнал:", args.trace)


if __name__ == "__main__":
    main()
