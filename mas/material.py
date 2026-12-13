from .base import Agent
from .messages import Message, AGREE, REFUSE, INFORM


class MaterialAgent(Agent):
    """Агент учёта материала M. Единственный, кто меняет запас пластика."""

    def __init__(self, stock, dispatcher="D"):
        super().__init__("M")
        self.dispatcher = dispatcher
        self.initial = dict(stock)
        self.replenished = {k: 0.0 for k in stock}
        self.free = dict(stock)
        self.res = {k: 0.0 for k in stock}
        self.used = {k: 0.0 for k in stock}
        self.reserves = {}   # (order, attempt) -> dict
        self.journal = []
        self._answers = {}   # (act, order, attempt) -> ответ, для идемпотентности

    def on_message(self, msg):
        if msg.sender != self.dispatcher:
            self.env.log("warn", f"M: команда не от диспетчера ({msg.sender}) отклонена")
            return
        if msg.act == "stock_level":
            self.on_stock_level(msg)
            return
        key = (msg.act, msg.data["order"], msg.data["attempt"])
        if key in self._answers:
            perf, data = self._answers[key]
            self.send(msg.reply(perf, **data))
            return
        super().on_message(msg)

    def on_stock_level(self, msg):
        k = msg.data["material"]
        self.send(msg.reply(INFORM, "stock_level", material=k, free=self.free.get(k, 0.0)))

    def _answer(self, msg, perf, **data):
        self._answers[(msg.act, msg.data["order"], msg.data["attempt"])] = (perf, data)
        self.send(msg.reply(perf, **data))

    def on_reserve(self, msg):
        d = msg.data
        k, m = d["material"], d["mass"]
        if self.free.get(k, 0) < m:
            # отказ не запоминаем: после пополнения тот же запрос может пройти
            self.send(msg.reply(REFUSE, order=d["order"], attempt=d["attempt"],
                                reason="нехватка", free=self.free.get(k, 0)))
            return
        # проверка и запись в одном обработчике - атомарно
        self.free[k] -= m
        self.res[k] += m
        rid = f"R-{d['order']}-{d['attempt']}"
        self.reserves[(d["order"], d["attempt"])] = {
            "id": rid, "order": d["order"], "attempt": d["attempt"],
            "printer": d["printer"], "material": k, "mass": m, "state": "reserved"}
        self.journal.append((self.env.t, "reserve", rid, k, m))
        self._answer(msg, AGREE, order=d["order"], attempt=d["attempt"],
                     reserve={"id": rid, "order": d["order"], "attempt": d["attempt"],
                              "printer": d["printer"]})

    def _close(self, msg, how):
        d = msg.data
        r = self.reserves.get((d["order"], d["attempt"]))
        if r is None or r["state"] != "reserved":
            self._answer(msg, REFUSE, order=d["order"], attempt=d["attempt"], reason="нет резерва")
            return
        k, m = r["material"], r["mass"]
        self.res[k] -= m
        if how == "consume":
            self.used[k] += m
            r["state"] = "consumed"
        else:
            self.free[k] += m
            r["state"] = "released"
        self.journal.append((self.env.t, how, r["id"], k, m))
        self._answer(msg, INFORM, order=d["order"], attempt=d["attempt"], done=how)
        if how == "release":
            self._notify_stock(k)

    def on_consume(self, msg):
        self._close(msg, "consume")

    def on_release(self, msg):
        self._close(msg, "release")

    def replenish(self, k, mass):
        self.free[k] = self.free.get(k, 0) + mass
        self.replenished[k] = self.replenished.get(k, 0) + mass
        self.journal.append((self.env.t, "replenish", "-", k, mass))
        self._notify_stock(k)

    def _notify_stock(self, k):
        self.send(Message(INFORM, "stock", self.name, self.dispatcher,
                          {"material": k, "free": self.free[k]}))
