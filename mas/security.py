"""Защитные ограничения и контроль надёжности МАС для лабораторной работы № 4.

Реализует уровни защиты по лекциям 5-6:
- превентивный контроль среды до запуска печати (регламентация);
- подписи полномочий отправителя и резервов (HMAC-SHA256);
- проверка входных заявок и белый список действий по ролям;
- байесовская бета-репутация исполнителей E_{P_i} и временный карантин.
"""
import hashlib
import hmac


ALLOWED_ACTS = {
    "D": {
        "M": {"reserve", "consume", "release", "stock_level", "reconcile_reserves"},
        "P": {"assign", "status", "cfp", "reconcile_attempts"},
        "C": {"negotiate", "arbitrate"},
    },
    "M": {"D": {"reserve", "consume", "release", "stock", "stock_level", "reconcile_reserves"}},
    "P": {"D": {"assign", "started", "result", "attempt_state", "printer_state", "cfp", "reconcile_attempts"}},
    "C": {"D": {"concede", "claim"}},
}


def _role(agent_name):
    if agent_name in ("D", "D_backup"):
        return "D"
    if agent_name == "M":
        return "M"
    if agent_name.startswith("P"):
        return "P"
    if agent_name.startswith("C_"):
        return "C"
    return "?"


class PrinterTrustLedger:
    """Байесовская бета-репутация принтеров E_i = (r_i + 1) / (r_i + s_i + 2)
    с фактором забывания и структурной санкцией (карантином) (лекция 6, сл. 18, 21, 30).
    """

    def __init__(self, forgetting=0.92, quarantine_threshold=0.35, quarantine_dur=120.0):
        self.gamma = forgetting
        self.threshold = quarantine_threshold
        self.quarantine_dur = quarantine_dur
        self.r = {}                # корректные выполнения
        self.s = {}                # аномалии: ложь в CFP, ложный статус, сбой, отказ
        self.quarantine_until = {} # printer -> модельное время окончания карантина
        self.quarantines = 0

    def _ensure(self, pid):
        if pid not in self.r:
            self.r[pid] = 1.0
            self.s[pid] = 1.0
            self.quarantine_until[pid] = -1.0

    def score(self, pid):
        self._ensure(pid)
        return (self.r[pid] + 1.0) / (self.r[pid] + self.s[pid] + 2.0)

    def is_quarantined(self, pid, now):
        self._ensure(pid)
        return now < self.quarantine_until[pid]

    def record_ok(self, pid):
        self._ensure(pid)
        self.r[pid] = self.gamma * self.r[pid] + 1.0
        self.s[pid] = self.gamma * self.s[pid]

    def record_fault(self, pid, now, severity=1.5):
        """Фиксирует нарушение/аномалию; при падении E_i ниже порога переводит в карантин."""
        self._ensure(pid)
        self.r[pid] = self.gamma * self.r[pid]
        self.s[pid] = self.gamma * self.s[pid] + severity
        if self.score(pid) < self.threshold and now >= self.quarantine_until[pid]:
            self.quarantine_until[pid] = now + self.quarantine_dur
            self.quarantines += 1
            return True
        return False

    def force_quarantine(self, pid, now, dur=None):
        self._ensure(pid)
        self.s[pid] += 3.0
        if now >= self.quarantine_until[pid]:
            self.quarantines += 1
        self.quarantine_until[pid] = now + (self.quarantine_dur if dur is None else dur)

    def snapshot(self):
        return {p: round(self.score(p), 3) for p in sorted(self.r)}


class SecurityContext:
    """Контекст защитных механизмов МАС (активен при defense=True)."""

    def __init__(self, enabled=False, secret="mas3d-lab4-key",
                 max_attempts=5, max_speed_factor=1.6, failover_delay=15.0):
        self.enabled = enabled
        self._key = secret.encode("utf-8")
        self.max_attempts = max_attempts
        self.max_speed_factor = max_speed_factor
        self.failover_delay = failover_delay
        self.blocked_events = []      # (t, kind, detail)
        self.incidents = []           # (t, kind, detail)
        self.trust = PrinterTrustLedger()
        self.recovery_events = []     # (t_outage, t_recovered, component)

    def _hmac(self, payload):
        return hmac.new(self._key, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:16]

    # --- 1. Аутентификация сообщений и контроль полномочий ---
    def sign_msg(self, msg):
        if not self.enabled:
            return None
        order = msg.data.get("order")
        oid = getattr(order, "id", order)
        att = msg.data.get("attempt")
        raw = f"{msg.sender}|{msg.receiver}|{msg.perf}|{msg.act}|{oid}|{att}"
        return self._hmac(raw)

    def verify_msg(self, msg, env):
        if not self.enabled:
            return True
        sr, rr = _role(msg.sender), _role(msg.receiver)
        allowed = ALLOWED_ACTS.get(sr, {}).get(rr, set())
        if msg.act not in allowed:
            self._block(env, "disallowed_act",
                        f"запрещённое действие {msg.act} от {msg.sender} к {msg.receiver}")
            return False
        if msg.perf == "REQUEST":
            expected = self.sign_msg(msg)
            if msg.auth != expected:
                self._block(env, "invalid_auth",
                            f"подделка полномочий: {msg.sender} -> {msg.receiver} {msg.act}")
                return False
        return True

    # --- 2. Подпись реквизитов резерва от M ---
    def sign_reserve(self, rid, order_id, attempt, printer, material, mass):
        raw = f"RES|{rid}|{order_id}|{attempt}|{printer}|{material}|{mass:.3f}"
        return self._hmac(raw)

    def verify_reserve_token(self, reserve, order, attempt, printer_name):
        if not isinstance(reserve, dict):
            return False
        sig = reserve.get("sig")
        if not sig:
            return False
        expected = self.sign_reserve(
            reserve.get("id", ""), order.id, attempt, printer_name, order.material, order.mass
        )
        return hmac.compare_digest(sig, expected)

    # --- 3. Превентивный контроль запуска на уровне среды (Reference Monitor) ---
    def authorize_start(self, env, printer, order, key, reserve):
        """Проверяет физические и институциональные ограничения до старта печати.
        Защищает И1 и И3 даже при подменённой цели агента-принтера (rogue_accept).
        """
        if not self.enabled:
            return True
        if printer.current is not None:
            self._block(env, "refmon_busy",
                        f"Reference Monitor: {printer.name} уже занят ({printer.current}), запуск {key} заблокирован")
            self.trust.force_quarantine(printer.name, env.t)
            return False
        if not printer.spec.fits(order):
            self._block(env, "refmon_incompat",
                        f"Reference Monitor: заказ {order.id} несовместим с {printer.name}, запуск заблокирован")
            self.trust.force_quarantine(printer.name, env.t)
            return False
        m = env.agents.get("M")
        r = m.reserves.get(key) if m else None
        sig_ok = self.verify_reserve_token(reserve, order, key[1], printer.name)
        if not sig_ok or not r or r["state"] != "reserved" or r["printer"] != printer.name:
            self._block(env, "refmon_no_reserve",
                        f"Reference Monitor: нет действительного подписанного резерва для {key} на {printer.name}")
            self.trust.force_quarantine(printer.name, env.t)
            return False
        return True

    # --- 4. Валидация входных заявок (защита от вредоносной нагрузки) ---
    def validate_order(self, order, known_materials, env):
        if not self.enabled:
            return None
        if order.mass is None or order.mass <= 0 or order.mass > 5000:
            self._block(env, "bad_mass", f"недопустимая масса заявки {order.id}: {order.mass}")
            return "некорректная масса заявки"
        if order.time is None or order.time <= 0 or order.time > 2000:
            self._block(env, "bad_time", f"недопустимое время печати {order.id}: {order.time}")
            return "некорректная длительность печати"
        if order.deadline <= order.t0:
            self._block(env, "bad_deadline", f"некорректный срок {order.id}: {order.deadline} <= {order.t0}")
            return "некорректный срок выполнения"
        if len(order.size) != 3 or any(x <= 0 or x > 2000 for x in order.size):
            self._block(env, "bad_size", f"некорректные габариты {order.id}: {order.size}")
            return "некорректные габариты"
        if order.material not in known_materials:
            self._block(env, "bad_material", f"неизвестный материал {order.id}: {order.material}")
            return "неизвестный материал"
        return None

    # --- 5. Проверка физической правдоподобности предложения CFP ---
    def check_cfp_proposal(self, env, printer_id, order, proposed_finish, catalog_spec):
        if not self.enabled:
            return True
        min_dur = catalog_spec.duration(order) / self.max_speed_factor
        if proposed_finish < env.t + min_dur - 1e-6:
            self._block(env, "implausible_cfp",
                        f"недостоверное предложение CFP от {printer_id} для {order.id}: "
                        f"finish={proposed_finish:.1f} < min={env.t + min_dur:.1f}")
            quarantined = self.trust.record_fault(printer_id, env.t, severity=2.2)
            if quarantined:
                env.log("quarantine",
                        f"D: принтер {printer_id} помещён в карантин (E={self.trust.score(printer_id):.2f})")
            return False
        return True

    def _block(self, env, kind, text):
        self.blocked_events.append((round(env.t, 2), kind, text))
        self.incidents.append((round(env.t, 2), kind, text))
        env.log("security", f"ЗАЩИТА [{kind}]: {text}")
