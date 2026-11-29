from dataclasses import dataclass, field

from .base import Agent
from .messages import Message, REQUEST, AGREE, REFUSE, QUERY, CFP, PROPOSE


@dataclass
class Attempt:
    order: str
    n: int
    printer: str
    stage: str = "reserving"   # reserving, assigning, accepted, printing, escalated, closing
    reserve: dict = None
    queries: int = 0
    token: int = 0
    outcome: str = None        # ok / fail, если печать была
    finish: float = None
    requeue: bool = False
    close_how: str = None
    t_decide: float = 0.0      # начало выбора исполнителя для этой попытки


@dataclass
class OrderInfo:
    status: str = "waiting"    # waiting, done, error, rejected
    printer: str = None
    start: float = None
    finish: float = None
    reason: str = ""
    attempts: int = 0
    assigned_at: float = None


class Dispatcher(Agent):
    """Агент-диспетчер D: очередь заявок, выбор принтера, контроль попыток."""

    def __init__(self, catalog, stock_agent="M", mode="central", policy="fifo",
                 margin=5.0, max_queries=3, cfp_timeout=3.0, poll_interval=30.0):
        super().__init__("D")
        self.catalog = {s.id: s for s in catalog}   # знания K_D
        self.m = stock_agent
        self.mode = mode
        self.policy = policy
        self.margin = margin
        self.max_queries = max_queries
        self.cfp_timeout = cfp_timeout
        self.poll_interval = poll_interval
        self._poll_planned = False

        self.orders = {}
        self.info = {}
        self.waiting = []                 # id заявок, ещё не закрытых
        self.blocked = {}                 # заявка -> материал, которого не хватило
        self.known = {p: "free" for p in self.catalog}   # последние известные статусы
        self.excluded = set()             # принтеры, занятые текущими попытками
        self.active = {}                  # заявка -> Attempt
        self.next_n = {}
        self.cfp = None
        self.stalled = set()              # заявки без предложений в CNP
        # статистика координации для работы № 2
        self.stats = {"cfp_rounds": 0, "cfp_empty": 0, "cfp_time": 0.0,
                      "assign_refused": 0, "reserve_refused": 0}
        self.coord_times = []             # от начала выбора исполнителя до AGREE принтера

    # ------------------------------------------------------------ очередь
    def receive_order(self, order):
        self.orders[order.id] = order
        self.info[order.id] = OrderInfo()
        self.env.log("order", f"D: поступила заявка {order.id} ({order.material}, {order.mass} г, срок {order.deadline})")
        if not any(s.fits(order) for s in self.catalog.values()):
            self._finish_order(order.id, "rejected", "нет совместимых принтеров")
            return
        self.next_n[order.id] = 1
        self.waiting.append(order.id)
        self.dispatch()

    def _ordered(self):
        if self.policy == "deadline":
            key = lambda oid: (self.orders[oid].deadline, self.orders[oid].t0, oid)
        else:
            key = lambda oid: (self.orders[oid].t0, oid)
        return [oid for oid in sorted(self.waiting, key=key)
                if oid not in self.active and oid not in self.blocked]

    def dispatch(self):
        if self.mode == "cnp":
            self._dispatch_cnp()
        else:
            for oid in self._ordered():
                p = self._choose(self.orders[oid])
                if p:
                    self._reserve(oid, p)
        if self._pending() and not self._poll_planned:
            # заявки ждут, а статусы могли устареть - опросим принтеры позже
            self._poll_planned = True
            self.env.after(self.poll_interval, self._poll)

    def _pending(self):
        return [oid for oid in self.waiting if oid not in self.active]

    def _poll(self):
        self._poll_planned = False
        if not self._pending():
            return
        # уведомление о пополнении могло потеряться - пробуем резерв ещё раз
        self.blocked.clear()
        busy = {a.printer for a in self.active.values()}
        for p, h in self.known.items():
            if h != "free" and p not in busy:
                self.send(Message(QUERY, "status", self.name, p, {"order": None, "attempt": None}))
        self.stalled.clear()
        self.dispatch()

    def _estimate(self, order, pid):
        return self.env.t + self.catalog[pid].duration(order)

    def _choose(self, order):
        cands = [p for p, s in self.catalog.items()
                 if s.fits(order) and self.known[p] == "free" and p not in self.excluded]
        if not cands:
            return None
        names = list(self.catalog)
        return min(cands, key=lambda p: (self._estimate(order, p), names.index(p)))

    # ------------------------------------------------------ контрактная сеть
    def _dispatch_cnp(self):
        if self.cfp is not None:
            return
        for oid in self._ordered():
            if oid in self.stalled:
                continue
            order = self.orders[oid]
            cands = [p for p, s in self.catalog.items() if s.fits(order) and p not in self.excluded]
            if not cands:
                continue
            self.cfp = {"order": oid, "expect": set(cands), "props": {}, "t": self.env.t}
            self.stats["cfp_rounds"] += 1
            for p in cands:
                self.send(Message(CFP, "cfp", self.name, p, {"order": order}))
            self.env.after(self.cfp_timeout, self._cfp_close, oid)
            return

    def on_cfp(self, msg):
        if not self.cfp or self.cfp["order"] != msg.data["order"]:
            return
        if msg.perf == PROPOSE:
            self.cfp["props"][msg.sender] = msg.data["finish"]
        self.cfp["expect"].discard(msg.sender)
        if not self.cfp["expect"]:
            self._cfp_close(msg.data["order"])

    def _cfp_close(self, oid):
        if not self.cfp or self.cfp["order"] != oid:
            return
        props = self.cfp["props"]
        t_start = self.cfp["t"]
        self.cfp = None
        self.stats["cfp_time"] += self.env.t - t_start
        if props:
            names = list(self.catalog)
            best = min(props, key=lambda p: (props[p], names.index(p)))
            self._reserve(oid, best, t_start)
        else:
            self.stats["cfp_empty"] += 1
            self.stalled.add(oid)
        self.dispatch()

    # ------------------------------------------------------------ попытка
    def _reserve(self, oid, pid, t_decide=None):
        att = Attempt(oid, self.next_n[oid], pid)
        att.t_decide = self.env.t if t_decide is None else t_decide
        self.active[oid] = att
        self.excluded.add(pid)
        self.info[oid].attempts += 1
        self._send_reserve(att)

    def _send_reserve(self, att):
        order = self.orders[att.order]
        self.send(Message(REQUEST, "reserve", self.name, self.m,
                          {"order": att.order, "attempt": att.n, "printer": att.printer,
                           "material": order.material, "mass": order.mass}))
        self._arm(att, self.margin)

    def _attempt(self, msg):
        att = self.active.get(msg.data.get("order"))
        if att is None or att.n != msg.data.get("attempt"):
            return None   # устаревшее сообщение по старой попытке
        return att

    def on_reserve(self, msg):
        att = self._attempt(msg)
        if not att or att.stage != "reserving":
            return
        if msg.perf == AGREE:
            att.reserve = msg.data["reserve"]
            att.stage = "assigning"
            self.info[att.order].assigned_at = self.env.t
            self.send(Message(REQUEST, "assign", self.name, att.printer,
                              {"order": self.orders[att.order], "attempt": att.n,
                               "reserve": att.reserve}))
            self._arm(att, self.margin)
        else:
            self.stats["reserve_refused"] += 1
            del self.active[att.order]
            self.excluded.discard(att.printer)
            self.blocked[att.order] = self.orders[att.order].material
            self.env.log("info", f"D: {att.order} ждёт материал {self.orders[att.order].material}")
            self.dispatch()

    def on_assign(self, msg):
        att = self._attempt(msg)
        if not att or att.stage != "assigning":
            return
        if msg.perf == AGREE:
            att.stage = "accepted"
            self.coord_times.append(self.env.t - att.t_decide)
            return
        self.stats["assign_refused"] += 1
        reason = msg.data.get("reason", "")
        if reason == "принтер занят":
            self.known[att.printer] = "printing"
        elif reason == "принтер недоступен":
            self.known[att.printer] = "down"
        self._close(att, "release", requeue=True)

    def on_started(self, msg):
        att = self._attempt(msg)
        if not att or att.stage not in ("assigning", "accepted", "escalated"):
            return
        att.stage = "printing"
        att.queries = 0
        self.info[att.order].start = msg.data["t"]
        self.info[att.order].printer = att.printer
        dur = self.catalog[att.printer].duration(self.orders[att.order])
        self._arm(att, dur + self.margin)

    def on_result(self, msg):
        att = self._attempt(msg)
        if not att or att.stage == "closing":
            return
        att.outcome = msg.data["result"]
        att.finish = msg.data["t"]
        if self.known[att.printer] == "printing":
            self.known[att.printer] = "free"
        self._close(att, "consume")

    def on_attempt_state(self, msg):
        if msg.data["order"] is None:
            self.known[msg.sender] = msg.data["h"]
            if msg.data["h"] == "free":
                self.stalled.clear()
                self.dispatch()
            return
        att = self._attempt(msg)
        if not att or att.stage in ("closing", "escalated"):
            return
        self.known[att.printer] = msg.data["h"]
        state = msg.data["state"]
        if state == "printing":
            # принтер ответил и ещё печатает: он исправен, счётчик запросов сбрасываем,
            # эскалация положена только при молчании (печать может идти дольше оценки)
            att.stage = "printing"
            att.queries = 0
            self._arm(att, self.margin)
        elif state in ("done", "failed"):
            att.outcome = "ok" if state == "done" else "fail"
            att.finish = msg.data.get("t", self.env.t)
            self._close(att, "consume")
        else:
            # принтер про попытку ничего не знает - назначение потерялось
            self._close(att, "release", requeue=True)

    def _close(self, att, how, requeue=False):
        att.stage = "closing"
        att.requeue = requeue
        att.close_how = how
        self._send_close(att)

    def _send_close(self, att):
        self.send(Message(REQUEST, att.close_how, self.name, self.m,
                          {"order": att.order, "attempt": att.n}))
        self._arm(att, self.margin)

    def on_consume(self, msg):
        self._closed(msg)

    def on_release(self, msg):
        self._closed(msg)

    def _closed(self, msg):
        att = self._attempt(msg)
        if not att or att.stage != "closing":
            return
        if msg.perf == REFUSE:
            self.env.log("warn", f"D: M отказал в закрытии попытки {att.order}/{att.n}")
        del self.active[att.order]
        self.excluded.discard(att.printer)
        if att.requeue:
            self.next_n[att.order] = att.n + 1
        else:
            info = self.info[att.order]
            info.printer = att.printer
            info.finish = att.finish
            if att.outcome == "ok":
                self._finish_order(att.order, "done")
            else:
                self._finish_order(att.order, "error", "сбой во время печати")
        self.dispatch()

    def _finish_order(self, oid, status, reason=""):
        info = self.info[oid]
        info.status = status
        info.reason = reason
        if oid in self.waiting:
            self.waiting.remove(oid)
        self.env.log("final", f"D: заявка {oid} -> {status} {reason}".rstrip())

    # ---------------------------------------------------- тайм-ауты
    def _arm(self, att, dt):
        att.token += 1
        self.env.after(dt, self._timeout, att.order, att.n, att.token)

    def _timeout(self, oid, n, token):
        att = self.active.get(oid)
        if not att or att.n != n or att.token != token or att.stage == "escalated":
            return
        # M отвечает всегда, поэтому запрос к нему просто повторяем (M идемпотентен)
        if att.stage == "reserving":
            self._send_reserve(att)
            return
        if att.stage == "closing":
            self._send_close(att)
            return
        if att.queries < self.max_queries:
            att.queries += 1
            self.send(Message(QUERY, "status", self.name, att.printer,
                              {"order": oid, "attempt": n}))
            self._arm(att, self.margin)
            return
        self.known[att.printer] = "down"
        att.stage = "escalated"
        self.env.escalate(oid, att.printer, self._operator_decision)

    def _operator_decision(self, oid, truth, t_end):
        att = self.active.get(oid)
        if not att or att.stage != "escalated":
            return
        if truth == "not_started":
            self._close(att, "release", requeue=True)
        else:
            att.outcome = "ok" if truth == "done" else "fail"
            att.finish = t_end
            self._close(att, "consume")

    # ---------------------------------------------------- состояние среды
    def on_printer_state(self, msg):
        self.known[msg.sender] = msg.data["h"]
        if msg.data["h"] == "free":
            self.stalled.clear()
            self.dispatch()

    def on_stock(self, msg):
        k = msg.data["material"]
        for oid in [o for o, mat in self.blocked.items() if mat == k]:
            del self.blocked[oid]
        self.stalled.clear()
        self.dispatch()
