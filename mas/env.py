import heapq
from collections import Counter
import json
import random


class Environment:
    """Событийная модель среды: часы, очередь событий, доставка сообщений.

    Сообщения доставляются только по рёбрам графа коммуникаций Re,
    всё остальное среда отбрасывает.
    """

    def __init__(self, edges, delay=0.5, loss=0.0, seed=1, operator_delay=15.0):
        self.t = 0.0
        self.edges = set(edges)
        self.delay = delay
        self.loss = loss
        self.rng = random.Random(seed)
        self.operator_delay = operator_delay
        self.agents = {}
        self._queue = []
        self._seq = 0
        self.trace = []
        self.sent = 0
        self.sent_by_act = Counter()   # число отправленных сообщений по действиям
        self.dropped = 0
        self.escalations = []
        self.audit = None      # проверка инвариантов, подключается снаружи
        self.security = None   # контекст защитных ограничений (работа № 4)
        self.verbose = False

    def add(self, agent):
        self.agents[agent.name] = agent
        agent.env = self

    def at(self, time, fn, *args):
        self._seq += 1
        heapq.heappush(self._queue, (time, self._seq, fn, args))

    def after(self, dt, fn, *args):
        self.at(self.t + dt, fn, *args)

    def log(self, kind, text, **extra):
        rec = {"t": round(self.t, 2), "kind": kind, "text": text, **extra}
        self.trace.append(rec)
        if self.verbose:
            print(f"[{self.t:7.2f}] {text}")

    def send(self, msg):
        msg.time = self.t
        if (msg.sender, msg.receiver) not in self.edges:
            self.dropped += 1
            self.log("drop", f"нет канала: {msg}")
            return
        self.sent += 1
        self.sent_by_act[msg.act] += 1
        if self.loss and self.rng.random() < self.loss:
            self.dropped += 1
            self.log("lost", f"потеряно: {msg}")
            return
        self.after(self.delay, self._deliver, msg)

    def _deliver(self, msg):
        self.log("msg", str(msg), perf=msg.perf, act=msg.act,
                 sender=msg.sender, receiver=msg.receiver)
        if self.security and not self.security.verify_msg(msg, self):
            self.dropped += 1
            return
        self.agents[msg.receiver].on_message(msg)

    # оператор лаборатории - не агент, а внешний интерфейс среды
    def escalate(self, order_id, printer_id, callback):
        self.escalations.append((round(self.t, 2), order_id, printer_id))
        self.log("escalate", f"эскалация оператору: заявка {order_id}, принтер {printer_id}")
        self.after(self.operator_delay, self._operator_check, order_id, printer_id, callback)

    def _operator_check(self, order_id, printer_id, callback):
        printer = self.agents[printer_id]
        truth = printer.true_outcome(order_id)
        if truth == "printing":
            # печать ещё идёт, оператор посмотрит позже
            self.after(self.operator_delay, self._operator_check, order_id, printer_id, callback)
            return
        self.log("operator", f"оператор: заявка {order_id} на {printer_id} -> {truth}")
        callback(order_id, truth, printer.attempt_end(order_id))

    def run(self, until=None):
        while self._queue:
            time, _, fn, args = heapq.heappop(self._queue)
            if until is not None and time > until:
                break
            self.t = time
            fn(*args)
            if self.audit:
                self.audit.check(self)

    def dump_trace(self, path):
        with open(path, "w", encoding="utf-8") as f:
            for rec in self.trace:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
