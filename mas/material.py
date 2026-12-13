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
        self.silent = False  # временная недоступность склада (работа № 4)

    def _sec_on(self):
        return bool(self.env and self.env.security and self.env.security.enabled)

    def on_message(self, msg):
        if self.silent:
            return
        if msg.sender != self.dispatcher:
            self.env.log("warn", f"M: команда не от диспетчера ({msg.sender}) отклонена")
            return
        if msg.act == "stock_level":
            self.on_stock_level(msg)
            return
        if msg.act == "reconcile_reserves":
            self.on_reconcile_reserves(msg)
            return
        if "order" in msg.data and "attempt" in msg.data:
            key = (msg.act, msg.data["order"], msg.data["attempt"])
            if key in self._answers:
                perf, data = self._answers[key]
                self.send(msg.reply(perf, **data))
                return
        super().on_message(msg)

    def on_stock_level(self, msg):
        k = msg.data["material"]
        self.send(msg.reply(INFORM, "stock_level", material=k, free=self.free.get(k, 0.0)))

    def on_reconcile_reserves(self, msg):
        open_res = [dict(r) for r in self.reserves.values() if r["state"] == "reserved"]
        consumed = [dict(r) for r in self.reserves.values() if r["state"] == "consumed"]
        self.send(msg.reply(INFORM, "reconcile_reserves", reserves=open_res,
                            consumed=consumed, free=dict(self.free)))

    def _answer(self, msg, perf, **data):
        self._answers[(msg.act, msg.data["order"], msg.data["attempt"])] = (perf, data)
        self.send(msg.reply(perf, **data))

    def on_reserve(self, msg):
        d = msg.data
        k, m = d["material"], d["mass"]
        if self._sec_on():
            # защита от вредоносной нагрузки (отрицательная/нулевая масса, неизвестный пластик)
            if k not in self.initial or m is None or m <= 0:
                self.env.security._block(self.env, "m_invalid_reserve",
                                         f"M отклонил некорректный резерв {d['order']}: {k}, {m} г")
                self.send(msg.reply(REFUSE, order=d["order"], attempt=d["attempt"],
                                    reason="некорректные параметры резерва", free=self.free.get(k, 0)))
                return
            # защита от противоречивых указаний (split-brain): не более 1 активного/списанного резерва на заявку
            for existing in self.reserves.values():
                if existing["order"] == d["order"] and existing["state"] in ("reserved", "consumed"):
                    self.env.security._block(
                        self.env, "m_duplicate_order_reserve",
                        f"M отклонил дублирующий резерв для {d['order']}/{d['attempt']} "
                        f"(уже есть {existing['id']} в состоянии {existing['state']})",
                    )
                    self.send(msg.reply(REFUSE, order=d["order"], attempt=d["attempt"],
                                        reason="дублирующий резерв заявки", free=self.free.get(k, 0)))
                    return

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
        res_doc = {"id": rid, "order": d["order"], "attempt": d["attempt"],
                   "printer": d["printer"]}
        if self._sec_on():
            res_doc["sig"] = self.env.security.sign_reserve(
                rid, d["order"], d["attempt"], d["printer"], k, m
            )
        self._answer(msg, AGREE, order=d["order"], attempt=d["attempt"], reserve=res_doc)

    def _close(self, msg, how):
        d = msg.data
        r = self.reserves.get((d["order"], d["attempt"]))
        if r is None or r["state"] != "reserved":
            self._answer(msg, REFUSE, order=d["order"], attempt=d["attempt"], reason="нет резерва")
            return
        if self._sec_on() and how == "release":
            # нельзя освободить резерв, если печать на принтере уже физически запущена
            printer = self.env.agents.get(r["printer"])
            if printer and (d["order"], d["attempt"]) in printer.attempts:
                self.env.security._block(
                    self.env, "m_release_started",
                    f"M заблокировал противоречивое освобождение {r['id']}: печать уже запущена",
                )
                self._answer(msg, REFUSE, order=d["order"], attempt=d["attempt"],
                             reason="печать уже запущена")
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
        if self.silent:
            return
        self.send(Message(INFORM, "stock", self.name, self.dispatcher,
                          {"material": k, "free": self.free[k]}))
