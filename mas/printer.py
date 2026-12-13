from .base import Agent
from .messages import Message, AGREE, REFUSE, INFORM, PROPOSE

FREE, PRINTING, DOWN = "free", "printing", "down"


class PrinterAgent(Agent):
    """Исполнитель P_i. Управляет только своим (виртуальным) принтером."""

    def __init__(self, spec, dispatcher="D"):
        super().__init__(spec.id)
        self.spec = spec
        self.dispatcher = dispatcher
        self.h = FREE
        self.current = None     # (order_id, attempt)
        self.attempts = {}      # (order_id, attempt) -> {"state", "start", "end"}
        self.silent = False     # агент завис и не отвечает
        # флаги диверсионного моделирования (работа № 4, по умолчанию выключены)
        self.lie_cfp_duration = None   # ложное сверхмалое время в PROPOSE
        self.rogue_accept_all = False  # подмена цели: отключает проверки C_P
        self.flapping_reason = None    # постоянный отказ с нестандартной причиной

    # --- проверки (предикат допустимости C_P) ---
    def _check_assign(self, msg):
        if self.rogue_accept_all:
            return None
        if self.flapping_reason:
            return self.flapping_reason
        order = msg.data["order"]
        res = msg.data["reserve"]
        if msg.sender != self.dispatcher:
            return "отправитель не диспетчер"
        if self.h != FREE:
            return "принтер занят" if self.h == PRINTING else "принтер недоступен"
        if not self.spec.fits(order):
            return "несовместим"
        if (res.get("order"), res.get("attempt"), res.get("printer")) != \
                (order.id, msg.data["attempt"], self.name):
            return "реквизиты резерва не совпадают"
        if self.env and self.env.security and self.env.security.enabled:
            if not self.env.security.verify_reserve_token(res, order, msg.data["attempt"], self.name):
                self.env.security._block(
                    self.env, "p_invalid_reserve_sig",
                    f"{self.name} отклонил назначение {order.id}: подпись резерва недействительна",
                )
                return "недействительная подпись резерва"
        return None

    def on_message(self, msg):
        if self.silent:
            return
        super().on_message(msg)

    def on_cfp(self, msg):
        order = msg.data["order"]
        if self.lie_cfp_duration is not None and self.h == FREE and self.spec.fits(order):
            finish = self.env.t + self.lie_cfp_duration
            self.send(msg.reply(PROPOSE, order=order.id, finish=round(finish, 2)))
            return
        if self.h == FREE and self.spec.fits(order):
            finish = self.env.t + self.spec.duration(order)
            self.send(msg.reply(PROPOSE, order=order.id, finish=round(finish, 2)))
        else:
            self.send(msg.reply(REFUSE, order=order.id, reason=self.h))

    def on_assign(self, msg):
        order = msg.data["order"]
        key = (order.id, msg.data["attempt"])
        if key in self.attempts:
            # повтор команды - отвечаем тем, что уже известно
            self.send(msg.reply(AGREE, order=order.id, attempt=key[1]))
            return
        reason = self._check_assign(msg)
        if reason:
            self.send(msg.reply(REFUSE, order=order.id, attempt=key[1], reason=reason))
            return
        # превентивный контроль на уровне среды (Reference Monitor) при включённой защите
        if self.env and self.env.security and not self.env.security.authorize_start(
            self.env, self, order, key, msg.data["reserve"]
        ):
            self.send(msg.reply(REFUSE, order=order.id, attempt=key[1], reason="заблокировано Reference Monitor"))
            return
        self.send(msg.reply(AGREE, order=order.id, attempt=key[1]))
        self._start(order, key, msg.data["reserve"])

    def _start(self, order, key, reserve):
        if self.env.audit:
            self.env.audit.on_start(self, key, reserve, order)
        self.h = PRINTING
        self.current = key
        dur = self.spec.duration(order)
        self.attempts[key] = {"state": "printing", "start": self.env.t, "end": None}
        self._inform("started", order=key[0], attempt=key[1], t=round(self.env.t, 2))
        self._status()
        self.env.after(max(0.01, dur), self._finish, key, "ok")

    def _finish(self, key, result):
        att = self.attempts[key]
        if att["state"] != "printing":
            return  # попытку уже прервал сбой
        att["state"] = "done" if result == "ok" else "failed"
        att["end"] = self.env.t
        if self.current == key:
            self.current = None
        if self.h == PRINTING:
            self.h = FREE
        self._inform("result", order=key[0], attempt=key[1], result=result,
                     t=round(self.env.t, 2))
        self._status()

    def on_status(self, msg):
        if msg.data["order"] is None:
            # общий запрос состояния принтера
            self.send(msg.reply(INFORM, "attempt_state", order=None, attempt=None,
                                state="none", h=self.h))
            return
        key = (msg.data["order"], msg.data["attempt"])
        att = self.attempts.get(key)
        state = att["state"] if att else "none"
        data = {"order": key[0], "attempt": key[1], "state": state, "h": self.h}
        if att and att["end"] is not None:
            data["t"] = round(att["end"], 2)
        self.send(msg.reply(INFORM, "attempt_state", **data))

    def on_reconcile_attempts(self, msg):
        snap = {f"{oid}:{n}": dict(info) for (oid, n), info in self.attempts.items()}
        self.send(msg.reply(INFORM, "reconcile_attempts", h=self.h, attempts=snap))

    def _inform(self, act, **data):
        if not self.silent:
            self.send(Message(INFORM, act, self.name, self.dispatcher, data))

    def _status(self):
        self._inform("printer_state", h=self.h)

    # --- внешние события (сбои оборудования) ---
    def fail_current(self):
        if self.current:
            att = self.attempts[self.current]
            att["state"] = "failed"
            att["end"] = self.env.t
            key, self.current = self.current, None
            self._inform("result", order=key[0], attempt=key[1], result="fail",
                         t=round(self.env.t, 2))
        if self.h == PRINTING:
            self.h = FREE
        self._status()

    def go_down(self, duration):
        self.fail_current()
        self.h = DOWN
        self._status()
        self.env.after(duration, self._repair)

    def _repair(self):
        self.h = FREE
        self._status()

    def _last_attempt(self, order_id):
        found = None
        for (oid, _), att in self.attempts.items():
            if oid == order_id:
                found = att
        return found

    def true_outcome(self, order_id):
        """Фактическое состояние попытки - его видит только оператор."""
        att = self._last_attempt(order_id)
        return att["state"] if att else "not_started"

    def attempt_end(self, order_id):
        att = self._last_attempt(order_id)
        return att["end"] if att else None
