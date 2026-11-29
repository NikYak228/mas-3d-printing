from collections import defaultdict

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

    def _bad(self, env, code, text):
        self.violations.append((round(env.t, 2), code, text))
        env.log("violation", f"НАРУШЕНИЕ {code}: {text}")

    def on_start(self, printer, key, reserve):
        env = printer.env
        if printer.current is not None:
            self._bad(env, "И1", f"{printer.name} запускает вторую попытку")
        r = self.m.reserves.get(key)
        if not r or r["state"] != "reserved" or r["printer"] != printer.name:
            self._bad(env, "И3", f"запуск {key} на {printer.name} без резерва")

    def check(self, env):
        # И2: у принтера не больше одной действующей попытки со стороны D
        busy = defaultdict(int)
        for att in self.d.active.values():
            busy[att.printer] += 1
        for p, n in busy.items():
            if n > 1:
                self._bad(env, "И2", f"на {p} одновременно {n} назначения")
        # И4: баланс материала
        m = self.m
        for k in m.initial:
            left = m.initial[k] + m.replenished.get(k, 0)
            right = m.free[k] + m.res[k] + m.used[k]
            if abs(left - right) > EPS or min(m.free[k], m.res[k], m.used[k]) < -EPS:
                self._bad(env, "И4", f"баланс {k}: {left} != {right}")


def summary(env, dispatcher, audit):
    orders = dispatcher.orders
    info = dispatcher.info
    n = len(orders)
    done = [o for o in orders if info[o].status == "done"]
    in_time = [o for o in done if info[o].finish <= orders[o].deadline + EPS]
    flow = [info[o].finish - orders[o].t0 for o in done]
    wait = [info[o].assigned_at - orders[o].t0 for o in orders if info[o].assigned_at is not None]

    by_cls = defaultdict(lambda: [0, 0])
    for o in orders:
        by_cls[orders[o].cls][1] += 1
        if o in in_time:
            by_cls[orders[o].cls][0] += 1
    shares = {c: a / b for c, (a, b) in by_cls.items()}

    return {
        "orders": n,
        "done": len(done),
        "error": sum(info[o].status == "error" for o in orders),
        "rejected": sum(info[o].status == "rejected" for o in orders),
        "unfinished": sum(info[o].status == "waiting" for o in orders),
        "J1_in_time": len(in_time) / n if n else 0.0,
        "J2_mean_flow": sum(flow) / len(flow) if flow else 0.0,
        "J3_msgs_per_done": env.sent / len(done) if done else float("inf"),
        "J4_violations": len(audit.violations),
        "messages": env.sent,
        "dropped": env.dropped,
        "mean_wait_assign": sum(wait) / len(wait) if wait else 0.0,
        "in_time_by_class": shares,
        "egalitarian": min(shares.values()) if shares else 0.0,
        "escalations": len(env.escalations),
        "attempts": sum(info[o].attempts for o in orders),
        "coord_msgs": sum(env.sent_by_act[a] for a in ("cfp", "reserve", "assign")),
        "msgs_by_act": dict(env.sent_by_act),
        "mean_coord_time": (sum(dispatcher.coord_times) / len(dispatcher.coord_times)
                            if dispatcher.coord_times else 0.0),
        "lateness": sum(max(0.0, info[o].finish - orders[o].deadline) for o in done),
        **dispatcher.stats,
    }
