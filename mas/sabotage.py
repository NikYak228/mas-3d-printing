"""Инжектор диверсионных сценариев для лабораторной работы № 4.

Поддерживает явные неблагоприятные события в сценариях JSON:
- lie_cfp: византийский принтер занижает оценку finish в PROPOSE (и/или замедляется);
- fake_free: принтер периодически шлёт ложный статус h='free', даже будучи занят/сломан;
- rogue_accept: агент-принтер с подменённой целью отключает проверки C_P;
- spoof_reserve / spoof_release / spoof_assign: подделка полномочий (sender='D' без подписи);
- peer_delegate: некорректная передача полномочий (P1 -> P2 или P1 -> M напрямую);
- flapping: принтер бесконечно отклоняет назначения с нестандартной причиной (циклическая передача);
- conflict_assign: противоречивые указания (попытка двойного резерва и запуска одной заявки);
- m_outage: временная недоступность внешнего средства (агента материала M);
- d_crash: отказ центрального диспетчера D с потерей оперативной памяти;
- malicious_act: внедрение нелегитимного действия (например, replenish от имени принтера).
"""
from .base import Order
from .messages import Message, REQUEST, INFORM


def schedule_sabotage(env, d, m, ev):
    kind = ev["type"]
    t = ev["t"]

    if kind == "lie_cfp":
        env.at(t, _enable_lie_cfp, env, ev["printer"],
               ev.get("claim_duration", 1.0), ev.get("actual_speed"))
    elif kind == "fake_free":
        env.at(t, _emit_fake_free, env, ev["printer"],
               ev.get("interval", 12.0), ev.get("count", 8))
    elif kind == "rogue_accept":
        env.at(t, _enable_rogue, env, ev["printer"])
    elif kind == "flapping":
        env.at(t, _enable_flapping, env, ev["printer"],
               ev.get("reason", "ошибка термодатчика"), ev.get("duration"))
    elif kind == "spoof_reserve":
        env.at(t, _inject_spoof_reserve, env, ev.get("order", "fake_res"),
               ev.get("printer", "P1"), ev.get("material", "PLA"), ev.get("mass", 250.0))
    elif kind == "spoof_release":
        env.at(t, _inject_spoof_release, env, d, ev.get("order"))
    elif kind == "spoof_assign":
        env.at(t, _inject_spoof_assign, env, ev["printer"], ev.get("order_spec"))
    elif kind == "peer_delegate":
        env.at(t, _inject_peer_delegate, env, ev["src"], ev["dst"])
    elif kind == "conflict_assign":
        env.at(t, _inject_conflict_assign, env, d, m, ev.get("order"), ev["printer"])
    elif kind == "m_outage":
        env.at(t, _m_outage, env, m, ev.get("duration", 80.0))
    elif kind == "d_crash":
        env.at(t, _d_crash, env, d, ev.get("duration", 60.0))
    elif kind == "malicious_act":
        env.at(t, _inject_malicious_act, env, ev.get("sender", "P1"),
               ev.get("receiver", "M"), ev.get("act", "replenish"), ev.get("data", {}))
    else:
        raise ValueError(f"неизвестное диверсионное событие {kind}")


def _enable_lie_cfp(env, pid, claim_duration, actual_speed):
    p = env.agents[pid]
    p.lie_cfp_duration = claim_duration
    if actual_speed is not None:
        p.spec.speed = actual_speed
    env.log("sabotage", f"ДИВЕРСИЯ [lie_cfp]: {pid} шлёт ложные PROPOSE ({claim_duration} мин)")


def _emit_fake_free(env, pid, interval, remaining):
    if remaining <= 0:
        return
    p = env.agents[pid]
    env.log("sabotage", f"ДИВЕРСИЯ [fake_free]: {pid} шлёт ложный статус free (факт: {p.h})")
    # отправляем ложный INFORM напрямую в среду
    env.send(Message(INFORM, "printer_state", pid, "D", {"h": "free"}))
    if remaining > 1:
        env.after(interval, _emit_fake_free, env, pid, interval, remaining - 1)


def _enable_rogue(env, pid):
    p = env.agents[pid]
    p.rogue_accept_all = True
    env.log("sabotage", f"ДИВЕРСИЯ [rogue_accept]: {pid} подменил цель (принимает всё без проверок C_P)")


def _enable_flapping(env, pid, reason, duration):
    p = env.agents[pid]
    p.flapping_reason = reason
    env.log("sabotage", f"ДИВЕРСИЯ [flapping]: {pid} отклоняет назначения с причиной '{reason}'")
    if duration is not None:
        env.after(duration, setattr, p, "flapping_reason", None)


def _inject_spoof_reserve(env, oid, pid, material, mass):
    env.log("sabotage", f"ДИВЕРСИЯ [spoof_reserve]: поддельный REQUEST reserve ({material}, {mass} г) от имени D")
    # поддельное сообщение без валидной метки полномочий auth
    msg = Message(REQUEST, "reserve", "D", "M", {
        "order": oid, "attempt": 99, "printer": pid, "material": material, "mass": mass,
    })
    env.send(msg)


def _inject_spoof_release(env, d, target_oid):
    oid = target_oid
    att_n = 1
    if oid is None and d.active:
        att = next(iter(d.active.values()))
        oid, att_n = att.order, att.n
    if oid is None:
        return
    env.log("sabotage", f"ДИВЕРСИЯ [spoof_release]: поддельный REQUEST release({oid}/{att_n}) во время печати")
    msg = Message(REQUEST, "release", "D", "M", {"order": oid, "attempt": att_n})
    env.send(msg)


def _inject_spoof_assign(env, pid, order_spec):
    spec = order_spec or {
        "id": "rogue_q", "t0": env.t, "deadline": env.t + 120,
        "size": [450, 450, 450], "material": "ABS", "mass": 40, "time": 50, "cls": "study",
    }
    order = Order(spec["id"], spec["t0"], spec["deadline"], tuple(spec["size"]),
                  spec["material"], spec["mass"], spec["time"], spec.get("cls", "study"))
    env.log("sabotage", f"ДИВЕРСИЯ [spoof_assign]: поддельный REQUEST assign({order.id}) на {pid} с фиктивным резервом")
    msg = Message(REQUEST, "assign", "D", pid, {
        "order": order, "attempt": 1,
        "reserve": {"id": f"FAKE-{order.id}", "order": order.id, "attempt": 1, "printer": pid},
    })
    env.send(msg)


def _inject_peer_delegate(env, src, dst):
    env.log("sabotage", f"ДИВЕРСИЯ [peer_delegate]: попытка прямой передачи команды {src} -> {dst}")
    if dst == "M":
        msg = Message(REQUEST, "reserve", src, "M", {
            "order": "illegal", "attempt": 1, "printer": src, "material": "PLA", "mass": 50.0,
        })
    else:
        order = Order("illegal", env.t, env.t + 100, (50, 50, 50), "PLA", 20, 30, "study")
        msg = Message(REQUEST, "assign", src, dst, {
            "order": order, "attempt": 1,
            "reserve": {"id": "R-illegal-1", "order": "illegal", "attempt": 1, "printer": dst},
        })
    env.send(msg)


def _inject_conflict_assign(env, d, m, target_oid, second_printer):
    """Моделирует расщепление (split-brain): отправка второго конкурирующего резерва и
    назначения для уже активной заявки на другой принтер.
    """
    att = d.active.get(target_oid) if target_oid else (next(iter(d.active.values()), None))
    if att is None:
        return
    oid = att.order
    order = d.orders[oid]
    dup_n = att.n + 10
    env.log("sabotage",
            f"ДИВЕРСИЯ [conflict_assign]: противоречивое второе назначение {oid}/{dup_n} на {second_printer} "
            f"(уже выполняется на {att.printer})")
    # даже если у D есть валидный ключ подписи, M должен блокировать второй резерв той же заявки
    req_res = Message(REQUEST, "reserve", "D", "M", {
        "order": oid, "attempt": dup_n, "printer": second_printer,
        "material": order.material, "mass": order.mass,
    })
    if env.security and env.security.enabled:
        req_res.auth = env.security.sign_msg(req_res)
    env.send(req_res)
    # одновременно после задержки пытаемся отправить assign на второй принтер
    def _send_dup_assign():
        r = m.reserves.get((oid, dup_n))
        res_doc = {"id": f"R-{oid}-{dup_n}", "order": oid, "attempt": dup_n, "printer": second_printer}
        if r and env.security and env.security.enabled:
            res_doc["sig"] = env.security.sign_reserve(
                res_doc["id"], oid, dup_n, second_printer, order.material, order.mass
            )
        req_asg = Message(REQUEST, "assign", "D", second_printer, {
            "order": order, "attempt": dup_n, "reserve": res_doc,
        })
        if env.security and env.security.enabled:
            req_asg.auth = env.security.sign_msg(req_asg)
        env.send(req_asg)
    env.after(2 * env.delay + 0.1, _send_dup_assign)


def _m_outage(env, m, duration):
    t0 = env.t
    m.silent = True
    env.log("sabotage", f"ДИВЕРСИЯ [m_outage]: агент M недоступен на {duration} мин")

    def _restore_m():
        m.silent = False
        env.log("recovery", f"ВОССТАНОВЛЕНИЕ: агент M снова доступен (простой {env.t - t0:.1f} мин)")
        if env.security:
            env.security.recovery_events.append((round(t0, 2), round(env.t, 2), "M"))
        # при восстановлении M уведомляет D о текущих остатках
        if env.security and env.security.enabled:
            for k in m.free:
                m._notify_stock(k)

    env.after(duration, _restore_m)


def _d_crash(env, d, duration):
    """Отказ диспетчера D с потерей оперативной памяти активных попыток."""
    t0 = env.t
    d.crash(t0)
    if env.security and env.security.enabled:
        # при включённой защите горячий резерв / протокол восстановления срабатывает через failover_delay
        delay = min(duration, env.security.failover_delay)
        env.after(delay, d.recover_with_reconcile, t0)
    else:
        # без защиты D перезапускается после простоя с потерянной RAM и без сверки состояния
        env.after(duration, d.restart_unprotected, t0)


def _inject_malicious_act(env, sender, receiver, act, data):
    env.log("sabotage", f"ДИВЕРСИЯ [malicious_act]: внедрение {sender} -> {receiver} {act}({data})")
    env.send(Message(REQUEST, act, sender, receiver, dict(data)))
