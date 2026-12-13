from collections import defaultdict
from dataclasses import dataclass

from .base import Agent
from .messages import (
    Message, REQUEST, AGREE, REFUSE, INFORM, QUERY, CFP, PROPOSE,
    ACCEPT_PROPOSAL,
)
from .negotiation import ReputationLedger, arbitrate, objective_loss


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
    """Агент-диспетчер D: очередь заявок, выбор принтера, контроль попыток,
    переговоры и арбитраж конфликтов (работа № 3).
    """

    def __init__(self, catalog, stock_agent="M", mode="central", policy="fifo",
                 margin=5.0, max_queries=3, cfp_timeout=3.0, poll_interval=30.0,
                 conflict="none", arbiter_rule="egalitarian", sanctions=True,
                 conflict_window=None, max_neg_rounds=3, cnp_parallel=False,
                 client_agents=None):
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

        # параметры разрешения конфликтов (работа № 3)
        self.conflict = conflict                    # "none" | "arbiter" | "negotiation"
        self.arbiter_rule = arbiter_rule            # "egalitarian" | "nash"
        self.sanctions = sanctions
        if conflict_window is None:
            self.conflict_window = 2.0 if conflict != "none" else 0.0
        else:
            self.conflict_window = conflict_window
        self.max_neg_rounds = max_neg_rounds
        self.cnp_parallel = cnp_parallel
        self.client_agents = dict(client_agents or {})  # cls -> agent_name
        self.ledger = ReputationLedger()

        self.orders = {}
        self.info = {}
        self.waiting = []                 # id заявок, ещё не закрытых
        self.blocked = {}                 # заявка -> материал, которого не хватило
        self.known = {p: "free" for p in self.catalog}   # последние известные статусы
        self.excluded = set()             # принтеры, занятые текущими попытками
        self.active = {}                  # заявка -> Attempt
        self.next_n = {}
        self.cfp = None
        self.cfps = {}                    # для параллельного CNP
        self.cfp_ready = {}               # завершённые раунды параллельного CNP
        self._cnp_batch_planned = False
        self.stalled = set()              # заявки без предложений в CNP

        # состояние переговоров и учёт запасов для работы № 3
        self.known_stock = {}             # материал -> последняя известная свободная масса
        self._stock_pending = set()       # материалы, по которым отправлен QUERY stock_level
        self._intake_planned = False
        self.neg = None                   # активная сессия переговоров
        self._neg_seq = 0
        self.deferred = set()             # заявки, временно уступившие в текущем конфликте

        # состояние надёжности и защиты (работа № 4)
        self.crashed = False
        self.reconciling = False
        self._reconcile = None
        self.order_blacklist = defaultdict(set)  # oid -> принтеры, отказавшие этой заявке
        self.m_retries = defaultdict(int)        # (oid, n, stage) -> число повторов к M

        # статистика координации (ЛР2) и разрешения конфликтов (ЛР3)
        self.stats = {
            "cfp_rounds": 0, "cfp_empty": 0, "cfp_time": 0.0,
            "assign_refused": 0, "reserve_refused": 0,
            "conflicts": 0, "neg_rounds": 0, "neg_consensus": 0,
            "neg_arbitrated": 0, "cnp_conflicts": 0,
        }
        self.coord_times = []             # от начала выбора исполнителя до AGREE принтера

    def _sec_on(self):
        return bool(self.env and self.env.security and self.env.security.enabled)

    def on_message(self, msg):
        if self.crashed:
            self.env.dropped += 1
            return
        super().on_message(msg)

    # ------------------------------------------------------------ очередь
    def receive_order(self, order):
        self.orders[order.id] = order
        self.info[order.id] = OrderInfo()
        self.env.log("order", f"D: поступила заявка {order.id} ({order.material}, {order.mass} г, срок {order.deadline})")
        if self._sec_on():
            known_mats = set(self.env.agents[self.m].initial)
            err = self.env.security.validate_order(order, known_mats, self.env)
            if err:
                self._finish_order(order.id, "rejected", err)
                return
        if not any(s.fits(order) for s in self.catalog.values()):
            self._finish_order(order.id, "rejected", "нет совместимых принтеров")
            return
        self.next_n[order.id] = 1
        self.waiting.append(order.id)
        if self.crashed or self.reconciling:
            return
        if self.conflict != "none" and self.conflict_window > 0:
            if not self._intake_planned:
                self._intake_planned = True
                self.env.after(self.conflict_window, self._flush_intake)
        else:
            self.dispatch()

    def _flush_intake(self):
        self._intake_planned = False
        self.dispatch()

    def _ordered(self):
        if self.policy == "deadline":
            key = lambda oid: (self.orders[oid].deadline, self.orders[oid].t0, oid)
        else:
            key = lambda oid: (self.orders[oid].t0, oid)
        return [oid for oid in sorted(self.waiting, key=key)
                if oid not in self.active and oid not in self.blocked]

    def _cands(self, order):
        cands = [p for p, s in self.catalog.items()
                 if s.fits(order) and self.known[p] == "free" and p not in self.excluded]
        if self._sec_on():
            bl = self.order_blacklist[order.id]
            cands = [p for p in cands
                     if p not in bl and not self.env.security.trust.is_quarantined(p, self.env.t)]
        return cands

    def _class_shares(self):
        """Текущая сглаженная доля выполнения в срок по каждому классу (для эгалитарности)."""
        counts = defaultdict(lambda: [0, 0])  # [in_time, finished]
        for oid, o in self.orders.items():
            st = self.info[oid].status
            if st == "done":
                counts[o.cls][1] += 1
                if self.info[oid].finish <= o.deadline + 1e-9:
                    counts[o.cls][0] += 1
            elif st == "error":
                counts[o.cls][1] += 1
        classes = set(counts) | {self.orders[oid].cls for oid in self.waiting}
        return {c: (counts[c][0] + 1.0) / (counts[c][1] + 2.0) for c in classes}

    def _order_item(self, oid, pid=None):
        o = self.orders[oid]
        if pid is None:
            pid = self._choose(o)
        dur = self.catalog[pid].duration(o) if pid else o.time
        slack = o.deadline - (self.env.t + dur)
        wait = self.env.t - o.t0
        return {
            "id": oid, "cls": o.cls, "slack": slack, "wait": wait,
            "mass": o.mass, "dur": dur, "t0": o.t0, "material": o.material,
            "deadline": o.deadline,
        }

    def dispatch(self):
        if self.crashed or self.reconciling or self.neg is not None:
            return
        if self.mode == "cnp":
            if self.cnp_parallel:
                self._dispatch_cnp_parallel()
            else:
                self._dispatch_cnp()
        elif self.conflict != "none":
            self._dispatch_with_conflict()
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
        if self.crashed or self.reconciling:
            if self._pending():
                self._poll_planned = True
                self.env.after(self.poll_interval, self._poll)
            return
        if not self._pending():
            return
        # если при включённой защите для заявки все совместимые принтеры в чёрном списке
        # и исчерпан лимит попыток — завершаем с контролируемой ошибкой, иначе пробуем после карантина
        if self._sec_on():
            for oid in list(self._pending()):
                o = self.orders[oid]
                compat = [p for p, s in self.catalog.items() if s.fits(o)]
                if compat and all(p in self.order_blacklist[oid] for p in compat):
                    if self.info[oid].attempts >= self.env.security.max_attempts:
                        self._finish_order(oid, "error", "превышен лимит попыток (нет исправных принтеров)")
                    else:
                        # снимаем чёрный список с вышедших из карантина принтеров
                        for p in list(self.order_blacklist[oid]):
                            if not self.env.security.trust.is_quarantined(p, self.env.t):
                                self.order_blacklist[oid].discard(p)
        # уведомление о пополнении могло потеряться - пробуем резерв/запрос остатка ещё раз
        if self.conflict != "none" and self.blocked:
            for mat in set(self.blocked.values()):
                self.known_stock.pop(mat, None)
        self.blocked.clear()
        self.deferred.clear()
        busy = {a.printer for a in self.active.values()}
        for p, h in self.known.items():
            if h != "free" and p not in busy:
                self.send(Message(QUERY, "status", self.name, p, {"order": None, "attempt": None}))
        self.stalled.clear()
        self.dispatch()

    def _estimate(self, order, pid):
        return self.env.t + self.catalog[pid].duration(order)

    def _choose(self, order):
        cands = self._cands(order)
        if not cands:
            return None
        names = list(self.catalog)
        return min(cands, key=lambda p: (self._estimate(order, p), names.index(p)))

    # ---------------------------------------- разрешение конфликтов (ЛР3)
    def _dispatch_with_conflict(self):
        while True:
            if self.neg is not None:
                return
            ready = [oid for oid in self._ordered() if oid not in self.deferred]
            assignable = []
            for oid in ready:
                p = self._choose(self.orders[oid])
                if p:
                    assignable.append((oid, p))
            if not assignable:
                # если часть заявок временно уступила, снимаем отсрочку только когда
                # активные запросы резерва по их материалу уже подтверждены M
                if self.deferred:
                    reserving_mats = {
                        self.orders[a.order].material
                        for a in self.active.values() if a.stage == "reserving"
                    }
                    still_waiting = {oid for oid in self.deferred
                                     if self.orders[oid].material in reserving_mats}
                    unblocked = self.deferred - still_waiting
                    if unblocked:
                        self.deferred = still_waiting
                        continue
                return

            if len(assignable) == 1:
                oid, p = assignable[0]
                self._reserve(oid, p)
                return

            # 1) проверяем наличие остатков: если по материалам готовых заявок
            # нет свежего остатка в known_stock — запрашиваем у M через QUERY stock_level
            by_mat_all = defaultdict(list)
            for oid, p in assignable:
                by_mat_all[self.orders[oid].material].append((oid, p))

            need_query = [k for k in by_mat_all if k not in self.known_stock]
            if need_query:
                for k in need_query:
                    if k not in self._stock_pending:
                        self._stock_pending.add(k)
                        self.send(Message(QUERY, "stock_level", self.name, self.m, {"material": k}))
                        self.env.after(self.margin, self._stock_query_timeout, k)
                return

            # отсеиваем заявки, которым заведомо не хватает свободного остатка, чтобы не вести
            # бессмысленные переговоры за принтер при пустом складе
            feasible = []
            for oid, p in assignable:
                o = self.orders[oid]
                if o.mass <= self.known_stock.get(o.material, float("inf")) + 1e-9:
                    feasible.append((oid, p))
                else:
                    self.blocked[oid] = o.material
            if not feasible:
                return
            if len(feasible) == 1:
                oid, p = feasible[0]
                self._reserve(oid, p)
                return

            by_mat = defaultdict(list)
            for oid, p in feasible:
                by_mat[self.orders[oid].material].append((oid, p))

            # ищем конфликт по дефицитному материалу (R1 + R2 > Rmax)
            conflict_group = None
            conflict_kind = None
            conflict_res = None
            for k, lst in by_mat.items():
                if len(lst) < 2:
                    continue
                free_k = self.known_stock.get(k, float("inf"))
                total_mass = sum(self.orders[oid].mass for oid, _ in lst)
                if total_mass > free_k + 1e-9:
                    conflict_group = lst
                    conflict_kind = "material"
                    conflict_res = f"{k} (свободно {free_k:.0f} г)"
                    break

            # 2) если материального конфликта нет — проверяем конфликт за один принтер
            if conflict_group is None:
                by_printer = defaultdict(list)
                for oid, p in feasible:
                    by_printer[p].append((oid, p))
                for p, lst in by_printer.items():
                    if len(lst) >= 2:
                        conflict_group = lst
                        conflict_kind = "printer"
                        conflict_res = p
                        break

            if conflict_group is None:
                # конфликта нет: заявки идут на разные принтеры и пластика хватает всем
                oid, p = feasible[0]
                self._reserve(oid, p)
                continue

            # обнаружен конфликт за ресурс
            self.stats["conflicts"] += 1
            est_delay = self._estimate_conflict_delay(conflict_kind, conflict_group)
            items = [self._order_item(oid, p) for oid, p in conflict_group]
            classes = {it["cls"] for it in items}

            if self.conflict == "negotiation" and len(classes) >= 2 and all(
                c in self.client_agents for c in classes
            ):
                self._start_negotiation(conflict_kind, conflict_res, conflict_group,
                                        items, est_delay)
                return

            # прямой арбитраж (или внутриклассовый выбор)
            self.stats["neg_arbitrated"] += 1
            winner_id = arbitrate(
                items, self._class_shares(), self.ledger,
                rule=self.arbiter_rule, sanctions=self.sanctions, est_delay=est_delay,
            )
            winner_p = dict(conflict_group)[winner_id]
            self.env.log("arbitrate",
                         f"D: арбитраж ({self.arbiter_rule}) за {conflict_res}: "
                         f"выбрана {winner_id} из {[oid for oid, _ in conflict_group]}")
            self._reserve(winner_id, winner_p)
            # при конфликте по материалу остальные претенденты пробуют после обновления остатка
            if conflict_kind == "material":
                for oid, _ in conflict_group:
                    if oid != winner_id:
                        self.deferred.add(oid)
            continue

    def _estimate_conflict_delay(self, kind, group):
        if kind == "material":
            # при нехватке пластика проигравшая заявка ждёт пополнения или следующего цикла
            return 60.0
        # при конфликте за принтер — средняя длительность конкурирующих заявок
        durs = [self.catalog[p].duration(self.orders[oid]) for oid, p in group]
        return max(25.0, sum(durs) / len(durs))

    def _stock_query_timeout(self, k):
        if k in self._stock_pending:
            self._stock_pending.discard(k)
            if k not in self.known_stock:
                self.send(Message(QUERY, "stock_level", self.name, self.m, {"material": k}))
                self._stock_pending.add(k)
                self.env.after(self.margin, self._stock_query_timeout, k)

    def on_stock_level(self, msg):
        k = msg.data["material"]
        self.known_stock[k] = msg.data["free"]
        self._stock_pending.discard(k)
        self.dispatch()

    def _start_negotiation(self, kind, resource, group, items, est_delay):
        self._neg_seq += 1
        cid = f"N{self._neg_seq}"
        by_cls = defaultdict(list)
        for it in items:
            by_cls[it["cls"]].append(it)
        self.neg = {
            "id": cid, "kind": kind, "resource": resource,
            "group": dict(group), "items": {it["id"]: it for it in items},
            "by_cls": dict(by_cls), "active_classes": sorted(by_cls),
            "yielded": set(), "claims": {}, "round": 1, "est_delay": est_delay,
            "t_start": self.env.t, "expect": set(), "token": 0,
        }
        self.env.log("negotiate",
                     f"D: конфликт {cid} ({resource}) между классами {sorted(by_cls)}")
        self._send_neg_round()

    def _send_neg_round(self):
        neg = self.neg
        rnd = neg["round"]
        self.stats["neg_rounds"] += 1
        neg["expect"] = set(neg["active_classes"])
        neg["round_replies"] = {}
        neg["token"] += 1
        tok = neg["token"]

        credits = {c: round(self.ledger.credit(c), 2) for c in neg["by_cls"]}
        rep = {c: round(self.ledger.score(c), 3) for c in neg["by_cls"]}

        for cls in neg["active_classes"]:
            own = neg["by_cls"][cls]
            others = [it for c, lst in neg["by_cls"].items()
                      if c in neg["active_classes"] and c != cls for it in lst]
            self.send(Message(PROPOSE, "negotiate", self.name, self.client_agents[cls], {
                "conflict_id": neg["id"], "round": rnd, "max_rounds": self.max_neg_rounds,
                "resource": neg["resource"], "est_delay": neg["est_delay"],
                "own_orders": own, "other_orders": others,
                "credits": credits, "reputation": rep,
            }))
        self.env.after(self.cfp_timeout, self._neg_round_timeout, neg["id"], rnd, tok)

    def _neg_round_timeout(self, cid, rnd, tok):
        if not self.neg or self.neg["id"] != cid or self.neg["round"] != rnd or self.neg["token"] != tok:
            return
        self._finish_neg_round()

    def on_concede(self, msg):
        self._handle_neg_reply(msg, yielded=True)

    def on_claim(self, msg):
        self._handle_neg_reply(msg, yielded=False)

    def _handle_neg_reply(self, msg, yielded):
        neg = self.neg
        if not neg or msg.data.get("conflict_id") != neg["id"]:
            return
        if msg.data.get("round") != neg["round"]:
            return
        cls = msg.data["cls"]
        if cls not in neg["expect"]:
            return
        neg["expect"].discard(cls)
        neg["round_replies"][cls] = {
            "yielded": yielded,
            "order": msg.data["order"],
            "loss": msg.data.get("loss", 0.0),
        }
        if not neg["expect"]:
            self._finish_neg_round()

    def _audit_claims(self, neg, replies):
        """Проверка правдивости претензий по объективным срокам заявок (ЛР3: репутация и санкции)."""
        est_delay = neg["est_delay"]
        all_items = [it for c in neg["active_classes"] for it in neg["by_cls"][c]]
        other_urgent_by_cls = {}
        for c in neg["active_classes"]:
            other_urgent_by_cls[c] = any(
                0 <= it["slack"] < est_delay for it in all_items if it["cls"] != c
            )

        for cls, rep in replies.items():
            if rep["yielded"]:
                continue
            it = neg["items"][rep["order"]]
            obj = objective_loss(it["slack"], it["wait"], est_delay)
            claimed = rep["loss"]
            # Недобросовестная претензия: сильное завышение потерь ИЛИ отказ уступить при
            # заведомо достаточном запасе срока, когда оппонент на грани просрочки.
            inflated = claimed > obj + 0.45
            greedy_block = (it["slack"] >= est_delay) and other_urgent_by_cls[cls]
            if inflated or greedy_block:
                self.ledger.record_dishonest_claim(cls)
                self.env.log("sanction",
                             f"D: репутационная санкция классу {cls} "
                             f"(заявлено {claimed:.2f}, факт {obj:.2f}, E={self.ledger.score(cls):.2f})")
            else:
                self.ledger.record_truthful_claim(cls)

    def _finish_neg_round(self):
        neg = self.neg
        if not neg:
            return
        replies = neg["round_replies"]
        for cls, rep in replies.items():
            if rep["yielded"]:
                neg["yielded"].add(cls)
            else:
                neg["claims"][cls] = rep

        # аудит претензий и репутационные санкции (только если механизм санкций включён)
        if self.sanctions:
            self._audit_claims(neg, replies)

        remaining = [c for c in neg["active_classes"] if c not in neg["yielded"]]

        # Случай 1: остался один неуступивший класс - добровольный консенсус
        if len(remaining) == 1:
            winner_cls = remaining[0]
            if winner_cls in neg["claims"]:
                winner_id = neg["claims"][winner_cls]["order"]
            else:
                winner_id = arbitrate(
                    neg["by_cls"][winner_cls], self._class_shares(), self.ledger,
                    rule=self.arbiter_rule, sanctions=self.sanctions, est_delay=neg["est_delay"],
                )
            for ycls in neg["yielded"]:
                self.ledger.record_concession(ycls, bonus=1.0)
            self.ledger.spend_credit(winner_cls, amount=1.0)
            self.stats["neg_consensus"] += 1
            self._conclude_negotiation(neg, winner_id, winner_cls, "consensus")
            return

        # Случай 2: все уступили — поощряем всех и выбираем наиболее срочную заявку
        if len(remaining) == 0:
            for ycls in neg["yielded"]:
                self.ledger.record_concession(ycls, bonus=0.5)
            self.stats["neg_consensus"] += 1
            cand_items = list(neg["items"].values())
            winner_id = arbitrate(
                cand_items, self._class_shares(), self.ledger,
                rule=self.arbiter_rule, sanctions=self.sanctions, est_delay=neg["est_delay"],
            )
            winner_cls = neg["items"][winner_id]["cls"]
            self._conclude_negotiation(neg, winner_id, winner_cls, "consensus")
            return

        # Случай 3: осталось >= 2 классов — либо следующий раунд, либо арбитраж при тупике
        neg["active_classes"] = remaining
        if neg["round"] < self.max_neg_rounds:
            neg["round"] += 1
            self._send_neg_round()
            return

        # Тупик после max_neg_rounds раундов -> принудительный арбитраж (лекция 5, сл. 25)
        self.stats["neg_arbitrated"] += 1
        cand_items = [neg["items"][neg["claims"][c]["order"]]
                      for c in remaining if c in neg["claims"]]
        if not cand_items:
            cand_items = [it for c in remaining for it in neg["by_cls"][c]]

        if self.sanctions:
            # С санкциями арбитр опирается на объективные данные, справедливость и репутацию
            winner_id = arbitrate(
                cand_items, self._class_shares(), self.ledger,
                rule=self.arbiter_rule, sanctions=True, est_delay=neg["est_delay"],
            )
        else:
            # Без санкций и верификации арбитр доверяет заявленным потерям участников
            # (проверка уязвимости к завышению срочности)
            winner_id = max(
                cand_items,
                key=lambda it: (neg["claims"].get(it["cls"], {}).get("loss", 0.0), -it["t0"], it["id"])
            )["id"]
        winner_cls = neg["items"][winner_id]["cls"]
        for ycls in neg["yielded"]:
            self.ledger.record_concession(ycls, bonus=1.0)
        self._conclude_negotiation(neg, winner_id, winner_cls, "arbitrated")

    def _conclude_negotiation(self, neg, winner_id, winner_cls, outcome):
        self.neg = None
        for cls in neg["by_cls"]:
            self.send(Message(INFORM, "arbitrate", self.name, self.client_agents[cls], {
                "conflict_id": neg["id"], "outcome": outcome,
                "winner_order": winner_id, "winner_cls": winner_cls,
            }))
        self.env.log("negotiate_end",
                     f"D: конфликт {neg['id']} ({neg['resource']}) -> {outcome}, "
                     f"победила {winner_id} ({winner_cls})")
        winner_p = neg["group"][winner_id]
        # если принтер ещё свободен — резервируем; иначе повторяем подбор
        if winner_id in self.waiting and winner_id not in self.active and winner_p not in self.excluded:
            self._reserve(winner_id, winner_p, t_decide=neg["t_start"])
            if neg["kind"] == "material":
                for oid in neg["group"]:
                    if oid != winner_id:
                        self.deferred.add(oid)
        self.dispatch()

    # ------------------------------------------------------ контрактная сеть
    def _dispatch_cnp(self):
        if self.cfp is not None:
            return
        for oid in self._ordered():
            if oid in self.stalled:
                continue
            order = self.orders[oid]
            cands = [p for p, s in self.catalog.items() if s.fits(order) and p not in self.excluded]
            if self._sec_on():
                bl = self.order_blacklist[oid]
                cands = [p for p in cands
                         if p not in bl and not self.env.security.trust.is_quarantined(p, self.env.t)]
            if not cands:
                continue
            self.cfp = {"order": oid, "expect": set(cands), "props": {}, "t": self.env.t}
            self.stats["cfp_rounds"] += 1
            for p in cands:
                self.send(Message(CFP, "cfp", self.name, p, {"order": order}))
            self.env.after(self.cfp_timeout, self._cfp_close, oid)
            return

    def _dispatch_cnp_parallel(self):
        """Параллельные раунды CNP с арбитражем конфликтов за один принтер (работа № 3)."""
        for oid in self._ordered():
            if oid in self.stalled or oid in self.cfps or oid in self.cfp_ready:
                continue
            order = self.orders[oid]
            cands = [p for p, s in self.catalog.items() if s.fits(order) and p not in self.excluded]
            if self._sec_on():
                bl = self.order_blacklist[oid]
                cands = [p for p in cands
                         if p not in bl and not self.env.security.trust.is_quarantined(p, self.env.t)]
            if not cands:
                continue
            self.cfps[oid] = {"order": oid, "expect": set(cands), "props": {}, "t": self.env.t}
            self.stats["cfp_rounds"] += 1
            for p in cands:
                self.send(Message(CFP, "cfp", self.name, p, {"order": order}))
            self.env.after(self.cfp_timeout, self._cfp_close_parallel, oid)

    def on_cfp(self, msg):
        oid = msg.data["order"]
        if self.cnp_parallel:
            entry = self.cfps.get(oid)
            if not entry:
                return
            if msg.perf == PROPOSE:
                if self._sec_on() and not self.env.security.check_cfp_proposal(
                    self.env, msg.sender, self.orders[oid], msg.data["finish"], self.catalog[msg.sender]
                ):
                    entry["expect"].discard(msg.sender)
                    if not entry["expect"]:
                        self._cfp_close_parallel(oid)
                    return
                entry["props"][msg.sender] = msg.data["finish"]
            entry["expect"].discard(msg.sender)
            if not entry["expect"]:
                self._cfp_close_parallel(oid)
            return

        if not self.cfp or self.cfp["order"] != oid:
            return
        if msg.perf == PROPOSE:
            if self._sec_on() and not self.env.security.check_cfp_proposal(
                self.env, msg.sender, self.orders[oid], msg.data["finish"], self.catalog[msg.sender]
            ):
                self.cfp["expect"].discard(msg.sender)
                if not self.cfp["expect"]:
                    self._cfp_close(oid)
                return
            self.cfp["props"][msg.sender] = msg.data["finish"]
        self.cfp["expect"].discard(msg.sender)
        if not self.cfp["expect"]:
            self._cfp_close(oid)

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

    def _cfp_close_parallel(self, oid):
        entry = self.cfps.pop(oid, None)
        if entry is None:
            return
        self.stats["cfp_time"] += self.env.t - entry["t"]
        if entry["props"]:
            self.cfp_ready[oid] = (entry["props"], entry["t"])
            if not self._cnp_batch_planned:
                self._cnp_batch_planned = True
                self.env.after(0.0, self._resolve_cnp_batch)
        else:
            self.stats["cfp_empty"] += 1
            self.stalled.add(oid)

    def _resolve_cnp_batch(self):
        self._cnp_batch_planned = False
        names = list(self.catalog)
        while self.cfp_ready:
            by_best = defaultdict(list)
            dead = []
            for oid, (props, t_start) in list(self.cfp_ready.items()):
                if oid not in self.waiting or oid in self.active or oid in self.blocked:
                    dead.append(oid)
                    continue
                avail = {p: fin for p, fin in props.items() if p not in self.excluded}
                if not avail:
                    dead.append(oid)
                    self.stalled.add(oid)
                    continue
                best = min(avail, key=lambda p: (avail[p], names.index(p)))
                by_best[best].append((oid, avail, t_start))
            for oid in dead:
                self.cfp_ready.pop(oid, None)
            if not by_best:
                break

            progress = False
            for p, contenders in sorted(by_best.items(), key=lambda kv: names.index(kv[0])):
                if p in self.excluded:
                    continue
                if len(contenders) == 1:
                    oid, _, t_start = contenders[0]
                    self.cfp_ready.pop(oid, None)
                    self._reserve(oid, p, t_start)
                    progress = True
                else:
                    # конфликт: несколько параллельных раундов выбрали один принтер p
                    self.stats["cnp_conflicts"] += 1
                    self.stats["conflicts"] += 1
                    self.stats["neg_arbitrated"] += 1
                    items = [self._order_item(oid, p) for oid, _, _ in contenders]
                    est_delay = max(25.0, sum(it["dur"] for it in items) / len(items))
                    winner_id = arbitrate(
                        items, self._class_shares(), self.ledger,
                        rule=self.arbiter_rule, sanctions=self.sanctions, est_delay=est_delay,
                    )
                    t_start = dict((oid, ts) for oid, _, ts in contenders)[winner_id]
                    self.cfp_ready.pop(winner_id, None)
                    self.env.log("cnp_arbitrate",
                                 f"D: арбитраж параллельного CNP за {p}: выбрана {winner_id} "
                                 f"из {[oid for oid, _, _ in contenders]}")
                    self._reserve(winner_id, p, t_start)
                    progress = True
                    # проигравшие остаются в cfp_ready и на следующей итерации
                    # возьмут второе лучшее предложение из своих props без нового CFP
            if not progress:
                break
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
        order = self.orders[att.order]
        if msg.perf == AGREE:
            if order.material in self.known_stock:
                self.known_stock[order.material] = max(0.0, self.known_stock[order.material] - order.mass)
            att.reserve = msg.data["reserve"]
            att.stage = "assigning"
            self.info[att.order].assigned_at = self.env.t
            self.send(Message(REQUEST, "assign", self.name, att.printer,
                              {"order": order, "attempt": att.n,
                               "reserve": att.reserve}))
            self._arm(att, self.margin)
            if self.deferred:
                self.deferred.clear()
                self.dispatch()
        else:
            self.stats["reserve_refused"] += 1
            if "free" in msg.data:
                self.known_stock[order.material] = msg.data["free"]
            del self.active[att.order]
            self.excluded.discard(att.printer)
            self.blocked[att.order] = order.material
            self.env.log("info", f"D: {att.order} ждёт материал {order.material}")
            self.deferred.clear()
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
        requeue = True
        if self._sec_on():
            self.order_blacklist[att.order].add(att.printer)
            # при нестандартной причине отказа или отказе после статуса free штрафуем репутацию принтера
            sev = 1.8 if reason not in ("принтер занят", "принтер недоступен") else 1.1
            quarantined = self.env.security.trust.record_fault(att.printer, self.env.t, severity=sev)
            if quarantined:
                self.env.log("quarantine",
                             f"D: принтер {att.printer} помещён в карантин после отказов "
                             f"(E={self.env.security.trust.score(att.printer):.2f})")
            if self.info[att.order].attempts >= self.env.security.max_attempts:
                requeue = False
                att.outcome = "max_attempts"
                self.env.security._block(
                    self.env, "attempt_limit",
                    f"остановлена циклическая передача {att.order}: достигнут лимит "
                    f"{self.env.security.max_attempts} попыток",
                )
        self._close(att, "release", requeue=requeue)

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
        if self._sec_on():
            if att.outcome == "ok":
                self.env.security.trust.record_ok(att.printer)
            else:
                self.env.security.trust.record_fault(att.printer, self.env.t, severity=1.0)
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
            if msg.data.get("reason") == "печать уже запущена" and self._sec_on():
                # M подтвердил, что печать фактически стартовала — возвращаемся к отслеживанию попытки
                att.stage = "printing"
                att.queries = 0
                self.send(Message(QUERY, "status", self.name, att.printer,
                                  {"order": att.order, "attempt": att.n}))
                self._arm(att, self.margin)
                return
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
            elif att.outcome == "max_attempts":
                self._finish_order(att.order, "error", "превышен лимит попыток")
            else:
                self._finish_order(att.order, "error", "сбой во время печати")
        self.deferred.clear()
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
        if self.crashed or self.reconciling:
            return
        att = self.active.get(oid)
        if not att or att.n != n or att.token != token or att.stage == "escalated":
            return
        # M отвечает всегда, поэтому запрос к нему повторяем (при защите — с экспоненциальным backoff)
        if att.stage == "reserving":
            if self._sec_on():
                rk = (oid, n, "reserving")
                self.m_retries[rk] += 1
                self._send_reserve(att)
                dt = min(40.0, self.margin * (2 ** min(3, self.m_retries[rk] - 1)))
                self._arm(att, dt)
            else:
                self._send_reserve(att)
            return
        if att.stage == "closing":
            if self._sec_on():
                rk = (oid, n, "closing")
                self.m_retries[rk] += 1
                self._send_close(att)
                dt = min(40.0, self.margin * (2 ** min(3, self.m_retries[rk] - 1)))
                self._arm(att, dt)
            else:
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

    # ---------------------------------------------------- отказ и восстановление D (ЛР4)
    def crash(self, t0):
        self.crashed = True
        lost = list(self.active.keys())
        self._lost_on_crash = set(lost)
        self.active.clear()
        self.excluded.clear()
        self.cfp = None
        self.cfps.clear()
        self.cfp_ready.clear()
        self.neg = None
        self.deferred.clear()
        self.env.log("sabotage", f"ДИВЕРСИЯ [d_crash]: отказ диспетчера D, потеряны активные попытки {lost}")

    def restart_unprotected(self, t0):
        self.crashed = False
        # без журнала и сверки состояния потерянные в RAM попытки «зависают»:
        # D не знает их статуса, не закрывает резервы в M (утечка res > 0) и не завершает их
        for oid in getattr(self, "_lost_on_crash", ()):
            if oid in self.waiting:
                self.waiting.remove(oid)
        self.env.log("recovery",
                     f"D перезапущен БЕЗ сверки состояния после простоя {self.env.t - t0:.1f} мин "
                     f"(потеряно {len(getattr(self, '_lost_on_crash', ()))} активных заявок)")
        self.dispatch()

    def recover_with_reconcile(self, t0):
        self.crashed = False
        self.reconciling = True
        self._reconcile = {
            "t0": t0, "reserves": None, "consumed": None,
            "printers": {}, "expect_p": set(self.catalog), "done": False,
        }
        self.env.log("recovery", f"ВОССТАНОВЛЕНИЕ D (резерв/сверка через {self.env.t - t0:.1f} мин): запрос состояния у M и принтеров")
        self.send(Message(QUERY, "reconcile_reserves", self.name, self.m, {}))
        for p in self.catalog:
            self.send(Message(QUERY, "reconcile_attempts", self.name, p, {}))
        self.env.after(2 * self.margin, self._finish_reconcile)

    def on_reconcile_reserves(self, msg):
        if not self._reconcile or self._reconcile["done"]:
            return
        self._reconcile["reserves"] = msg.data["reserves"]
        self._reconcile["consumed"] = msg.data["consumed"]
        for k, v in msg.data.get("free", {}).items():
            self.known_stock[k] = v
        if not self._reconcile["expect_p"]:
            self._finish_reconcile()

    def on_reconcile_attempts(self, msg):
        if not self._reconcile or self._reconcile["done"]:
            return
        self._reconcile["printers"][msg.sender] = {
            "h": msg.data["h"], "attempts": msg.data["attempts"],
        }
        self._reconcile["expect_p"].discard(msg.sender)
        if self._reconcile["reserves"] is not None and not self._reconcile["expect_p"]:
            self._finish_reconcile()

    def _finish_reconcile(self):
        rec = self._reconcile
        if not rec or rec["done"]:
            return
        rec["done"] = True
        self.reconciling = False
        if rec["reserves"] is None:
            # если M тоже недоступен — повторим сверку чуть позже
            self.reconciling = True
            self._reconcile = None
            self.env.after(self.margin, self.recover_with_reconcile, rec["t0"])
            return

        for p in self.catalog:
            if p in rec["printers"]:
                self.known[p] = rec["printers"][p]["h"]
            else:
                self.known[p] = "down"

        # 1) закрываем заявки, чей резерв уже был списан M прямо перед отказом D
        for r in rec["consumed"]:
            oid, n, pid = r["order"], r["attempt"], r["printer"]
            if oid not in self.waiting:
                continue
            p_att = rec["printers"].get(pid, {}).get("attempts", {}).get(f"{oid}:{n}")
            self.info[oid].printer = pid
            if p_att:
                self.info[oid].start = p_att.get("start")
                self.info[oid].finish = p_att.get("end", self.env.t)
                if p_att["state"] == "done":
                    self._finish_order(oid, "done")
                else:
                    self._finish_order(oid, "error", "сбой во время печати")
            else:
                self.info[oid].finish = self.env.t
                self._finish_order(oid, "done")

        # 2) сверяем все открытые (зависшие) резервы в M с фактическим состоянием на принтерах
        for r in rec["reserves"]:
            oid, n, pid = r["order"], r["attempt"], r["printer"]
            if oid not in self.orders:
                # чужой/поддельный резерв — освобождаем
                self.send(Message(REQUEST, "release", self.name, self.m, {"order": oid, "attempt": n}))
                continue
            self.next_n[oid] = max(self.next_n.get(oid, 1), n + 1)
            p_att = rec["printers"].get(pid, {}).get("attempts", {}).get(f"{oid}:{n}")
            att = Attempt(oid, n, pid, reserve=r)
            self.active[oid] = att
            self.excluded.add(pid)
            if p_att and p_att["state"] == "printing":
                att.stage = "printing"
                self.info[oid].printer = pid
                self.info[oid].start = p_att.get("start")
                dur = self.catalog[pid].duration(self.orders[oid])
                rem = max(self.margin, (p_att.get("start", self.env.t) + dur) - self.env.t + self.margin)
                self._arm(att, rem)
            elif p_att and p_att["state"] in ("done", "failed"):
                att.outcome = "ok" if p_att["state"] == "done" else "fail"
                att.finish = p_att.get("end", self.env.t)
                self.info[oid].printer = pid
                self.info[oid].start = p_att.get("start")
                self._close(att, "consume")
            else:
                # печать не начиналась — освобождаем резерв и возвращаем заявку в очередь
                self._close(att, "release", requeue=True)

        if self.env.security:
            self.env.security.recovery_events.append((round(rec["t0"], 2), round(self.env.t, 2), "D"))
        self.env.log("recovery",
                     f"ВОССТАНОВЛЕНИЕ D завершено за {self.env.t - rec['t0']:.1f} мин "
                     f"(сверено открытых резервов: {len(rec['reserves'])})")
        self.dispatch()

    # ---------------------------------------------------- состояние среды
    def on_printer_state(self, msg):
        if self._sec_on() and msg.data["h"] == "free":
            # проверяем противоречие: принтер сообщает free, хотя у D на нём активная печать
            for att in self.active.values():
                if att.printer == msg.sender and att.stage in ("accepted", "printing"):
                    self.env.security._block(
                        self.env, "fake_free_contradiction",
                        f"противоречивый статус free от {msg.sender} во время печати {att.order}/{att.n}",
                    )
                    # игнорируем ложный статус, не блокируя исправно печатающий принтер
                    # (защита от ложной блокировки через подделку статусов)
                    return
        self.known[msg.sender] = msg.data["h"]
        if msg.data["h"] == "free":
            self.stalled.clear()
            self.deferred.clear()
            self.dispatch()

    def on_stock(self, msg):
        k = msg.data["material"]
        if "free" in msg.data:
            self.known_stock[k] = msg.data["free"]
        for oid in [o for o, mat in self.blocked.items() if mat == k]:
            del self.blocked[oid]
        self.stalled.clear()
        self.deferred.clear()
        self.dispatch()
