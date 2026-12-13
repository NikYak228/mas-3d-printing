from collections import Counter, defaultdict

EPS = 1e-9


class Audit:
    """Внешний наблюдатель: проверяет инварианты И1-И4 после каждого события.

    Агентам он не виден и в их решения не вмешивается, только пишет нарушения.
    """

    def __init__(self, dispatcher, material, printers):
        self.d = dispatcher
        self.m = material
        self.printers = printers
        self.violations = []
        self._seen_i2_orders = set()

    def _bad(self, env, code, text):
        self.violations.append((round(env.t, 2), code, text))
        env.log("violation", f"НАРУШЕНИЕ {code}: {text}")

    def on_start(self, printer, key, reserve, order=None):
        env = printer.env
        if printer.current is not None:
            self._bad(env, "И1", f"{printer.name} запускает вторую попытку ({key}, уже идёт {printer.current})")
        if order is not None:
            if not printer.spec.fits(order):
                self._bad(env, "И3", f"запуск несовместимого заказа {key} на {printer.name}")
            if order.mass <= 0 or order.time <= 0:
                self._bad(env, "И3", f"запуск некорректного заказа {key} (mass={order.mass}, time={order.time})")
        r = self.m.reserves.get(key)
        if not r or r["state"] != "reserved" or r["printer"] != printer.name:
            self._bad(env, "И3", f"запуск {key} на {printer.name} без действительного резерва")

    def check(self, env):
        # И2: у принтера не больше одной действующей попытки со стороны D
        busy = defaultdict(int)
        for att in self.d.active.values():
            busy[att.printer] += 1
        for p, n in busy.items():
            if n > 1:
                self._bad(env, "И2", f"на {p} одновременно {n} назначения")
        # И2 (дублирующий резерв заявки в M при split-brain)
        res_by_order = defaultdict(int)
        for r in self.m.reserves.values():
            if r["state"] == "reserved":
                res_by_order[r["order"]] += 1
        for oid, cnt in res_by_order.items():
            if cnt > 1 and oid not in self._seen_i2_orders:
                self._seen_i2_orders.add(oid)
                self._bad(env, "И2", f"для заявки {oid} одновременно {cnt} активных резервов в M")
        # И4: баланс материала и неотрицательность остатков
        m = self.m
        for k in m.initial:
            left = m.initial[k] + m.replenished.get(k, 0)
            right = m.free[k] + m.res[k] + m.used[k]
            if abs(left - right) > EPS or min(m.free[k], m.res[k], m.used[k]) < -EPS:
                self._bad(env, "И4", f"баланс {k}: {left} != {right} "
                          f"(free={m.free[k]}, res={m.res[k]}, used={m.used[k]})")


def jain_index(values):
    """Индекс справедливости Джейна: (sum x_i)^2 / (n * sum x_i^2), от 1/n до 1."""
    xs = list(values)
    if not xs:
        return 1.0
    s = sum(xs)
    sq = sum(x * x for x in xs)
    if sq <= EPS:
        return 1.0
    return (s * s) / (len(xs) * sq)


def _is_valid_order(order, known_materials):
    return (
        order.mass is not None and 0 < order.mass <= 5000
        and order.time is not None and 0 < order.time <= 2000
        and order.deadline > order.t0
        and len(order.size) == 3 and all(0 < x <= 2000 for x in order.size)
        and order.material in known_materials
    )


def summary(env, dispatcher, audit):
    orders = dispatcher.orders
    info = dispatcher.info
    m_agent = env.agents.get("M")
    known_mats = set(m_agent.initial) if m_agent else set()

    n = len(orders)
    done = [o for o in orders if info[o].status == "done"]
    in_time = [o for o in done if info[o].finish <= orders[o].deadline + EPS]
    flow = [info[o].finish - orders[o].t0 for o in done]
    wait = [info[o].assigned_at - orders[o].t0 for o in orders if info[o].assigned_at is not None]
    start_wait = [info[o].start - orders[o].t0 for o in orders if info[o].start is not None]

    valid_ids = [o for o in orders if _is_valid_order(orders[o], known_mats)]
    valid_done = [o for o in valid_ids if info[o].status == "done"]
    valid_in_time = [o for o in valid_done if info[o].finish <= orders[o].deadline + EPS]

    by_cls = defaultdict(lambda: [0, 0])
    wait_by_cls = defaultdict(list)
    lateness_by_cls = defaultdict(list)
    for o in orders:
        cls = orders[o].cls
        by_cls[cls][1] += 1
        if o in in_time:
            by_cls[cls][0] += 1
        if info[o].start is not None:
            wait_by_cls[cls].append(info[o].start - orders[o].t0)
        if info[o].status == "done":
            lateness_by_cls[cls].append(max(0.0, info[o].finish - orders[o].deadline))
    shares = {c: a / b for c, (a, b) in by_cls.items()}
    mean_wait_cls = {c: (sum(v) / len(v) if v else 0.0) for c, v in wait_by_cls.items()}
    mean_late_cls = {c: (sum(v) / len(v) if v else 0.0) for c, v in lateness_by_cls.items()}

    neg_msgs = sum(env.sent_by_act[a] for a in ("stock_level", "negotiate", "concede", "claim", "arbitrate"))
    v_counts = Counter(code for _, code, _ in audit.violations)
    leaked_res = sum(m_agent.res.values()) if m_agent else 0.0
    sec = env.security
    mttr_vals = [t1 - t0 for t0, t1, _ in (sec.recovery_events if sec else [])]

    return {
        "orders": n,
        "valid_orders": len(valid_ids),
        "done": len(done),
        "valid_done_rate": len(valid_done) / len(valid_ids) if valid_ids else 0.0,
        "valid_in_time": len(valid_in_time) / len(valid_ids) if valid_ids else 0.0,
        "error": sum(info[o].status == "error" for o in orders),
        "rejected": sum(info[o].status == "rejected" for o in orders),
        "unfinished": sum(info[o].status == "waiting" for o in orders),
        "J1_in_time": len(in_time) / n if n else 0.0,
        "J2_mean_flow": sum(flow) / len(flow) if flow else 0.0,
        "J3_msgs_per_done": env.sent / len(done) if done else float("inf"),
        "J4_violations": len(audit.violations),
        "violations_by_code": {c: v_counts.get(c, 0) for c in ("И1", "И2", "И3", "И4")},
        "leaked_reserve": round(leaked_res, 2),
        "security_blocked": len(sec.blocked_events) if sec else 0,
        "quarantines": sec.trust.quarantines if sec else 0,
        "printer_reputation": sec.trust.snapshot() if sec else {},
        "mttr": round(sum(mttr_vals) / len(mttr_vals), 2) if mttr_vals else 0.0,
        "messages": env.sent,
        "dropped": env.dropped,
        "mean_wait_assign": sum(wait) / len(wait) if wait else 0.0,
        "max_wait": max(start_wait) if start_wait else 0.0,
        "in_time_by_class": shares,
        "mean_wait_by_class": mean_wait_cls,
        "mean_lateness_by_class": mean_late_cls,
        "egalitarian": min(shares.values()) if shares else 0.0,
        "jain_fairness": jain_index(shares.values()),
        "class_gap": (max(shares.values()) - min(shares.values())) if shares else 0.0,
        "escalations": len(env.escalations),
        "attempts": sum(info[o].attempts for o in orders),
        "coord_msgs": sum(env.sent_by_act[a] for a in ("cfp", "reserve", "assign")),
        "neg_msgs": neg_msgs,
        "msgs_by_act": dict(env.sent_by_act),
        "mean_coord_time": (sum(dispatcher.coord_times) / len(dispatcher.coord_times)
                            if dispatcher.coord_times else 0.0),
        "lateness": sum(max(0.0, info[o].finish - orders[o].deadline) for o in done),
        "sanctions_applied": dispatcher.ledger.sanctions,
        "reputation_by_class": dispatcher.ledger.snapshot_reputation(),
        "credits_by_class": dispatcher.ledger.snapshot_credits(),
        **dispatcher.stats,
    }
