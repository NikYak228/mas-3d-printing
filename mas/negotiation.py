"""Механизмы разрешения конфликтов для работы № 3:
репутация (байесовская бета-модель), кредиты уступок, санкции и арбитраж (эгалитарный / Нэша).
"""
import math


class ReputationLedger:
    """Реестр репутации и кредитов уступок классов заявок у диспетчера D.

    Ожидаемая надёжность (кооперативность) класса r по байесовской бета-модели
    (лекция 6, слайд 21):
        E_r = (alpha_r + 1) / (alpha_r + beta_r + 2)
    с фактором забывания gamma для адаптации к изменению поведения агента.
    """

    def __init__(self, forgetting=0.95, sanction_threshold=0.38):
        self.gamma = forgetting
        self.sanction_threshold = sanction_threshold
        self.alpha = {}       # положительные кооперативные действия
        self.beta = {}        # нарушения / недобросовестные претензии
        self.credits = {}     # кредиты доверия за добровольные уступки (лекция 5, сл. 13)
        self.sanctions = 0    # число применённых репутационных санкций
        self.sanctions_by_cls = {}

    def _ensure(self, cls):
        if cls not in self.alpha:
            self.alpha[cls] = 1.0
            self.beta[cls] = 1.0
            self.credits[cls] = 0.0
            self.sanctions_by_cls[cls] = 0

    def score(self, cls):
        self._ensure(cls)
        return (self.alpha[cls] + 1.0) / (self.alpha[cls] + self.beta[cls] + 2.0)

    def credit(self, cls):
        self._ensure(cls)
        return self.credits[cls]

    def record_concession(self, cls, bonus=1.0):
        """Позитивная санкция (поощрение): начисление кредита уступки и рост репутации."""
        self._ensure(cls)
        self.alpha[cls] = self.gamma * self.alpha[cls] + 1.0
        self.beta[cls] = self.gamma * self.beta[cls]
        self.credits[cls] = min(6.0, self.credits[cls] + bonus)

    def spend_credit(self, cls, amount=1.0):
        self._ensure(cls)
        self.credits[cls] = max(0.0, self.credits[cls] - amount)

    def record_truthful_claim(self, cls):
        """Обоснованное настаивание (заявка действительно на грани срыва срока)."""
        self._ensure(cls)
        self.alpha[cls] = self.gamma * self.alpha[cls] + 0.2
        self.beta[cls] = self.gamma * self.beta[cls]

    def record_dishonest_claim(self, cls, severity=2.2):
        """Репутационная санкция за завышение срочности при большом запасе."""
        self._ensure(cls)
        self.alpha[cls] = self.gamma * self.alpha[cls]
        self.beta[cls] = self.gamma * self.beta[cls] + severity
        self.credits[cls] = max(0.0, self.credits[cls] - 0.5)
        self.sanctions += 1
        self.sanctions_by_cls[cls] += 1

    def weight(self, cls, sanctions_enabled=True):
        """Весовой коэффициент класса в арбитраже с учётом санкций."""
        if not sanctions_enabled:
            return 1.0
        e = self.score(cls)
        # при падении репутации ниже порога применяется структурная санкция (понижение приоритета)
        if e < self.sanction_threshold:
            return 0.25 + 0.8 * e
        return 0.55 + 0.9 * e

    def snapshot_reputation(self):
        return {c: round(self.score(c), 3) for c in sorted(self.alpha)}

    def snapshot_credits(self):
        return {c: round(self.credits[c], 2) for c in sorted(self.credits)}


def objective_loss(slack, wait, est_delay):
    """Объективная оценка потерь заявки от откладывания на est_delay (известна D)."""
    if slack < 0:
        return 0.22 + 0.12 * min(2.0, wait / 120.0)
    if slack < est_delay:
        tightness = 1.0 - max(0.0, slack) / max(est_delay, 1.0)
        return 0.85 + 0.35 * tightness + 0.20 * min(1.5, wait / 120.0)
    margin = slack - est_delay
    return max(0.05, 0.35 / (1.0 + margin / max(est_delay, 20.0)))


def arbitrate(candidates, class_shares, ledger, rule="egalitarian",
              sanctions=True, est_delay=60.0, starvation_wait=240.0):
    """Выбор победителя из списка конфликтующих заявок.

    candidates: список словарей {id, cls, slack, wait, mass, dur, t0}
    class_shares: {cls: сглаженная текущая доля выполнения в срок (0..1)}
    rule:
      - "egalitarian": минимизация максимального разочарования (лекция 5, сл. 25),
        учёт отстающего класса, срочности, старения и кредитов уступок;
      - "nash": арбитраж Нэша max prod (U_i - U_conflict)^w_i (лекция 5, сл. 25).
    """
    if len(candidates) == 1:
        return candidates[0]["id"]

    if rule == "nash":
        return _arbitrate_nash(candidates, class_shares, ledger, sanctions,
                               est_delay, starvation_wait)
    return _arbitrate_egalitarian(candidates, class_shares, ledger, sanctions,
                                  est_delay, starvation_wait)


def _arbitrate_egalitarian(candidates, class_shares, ledger, sanctions,
                           est_delay, starvation_wait):
    def score(c):
        cls = c["cls"]
        share = class_shares.get(cls, 0.5)
        slack = c["slack"]
        wait = c["wait"]
        cred = ledger.credit(cls)
        rep_w = ledger.weight(cls, sanctions)

        # Защита от эффекта домино (EDF): выполнимые заявки идут перед уже просроченными,
        # но при длительном ожидании > starvation_wait срабатывает защита от голодания.
        feasible_tier = 1 if (slack >= 0 or wait >= starvation_wait) else 0

        # Чем меньше текущая доля класса в срок, тем выше приоритет (эгалитарность)
        fairness_term = 1.35 * (1.0 - share)
        # Срочность: малый положительный запас срока даёт резкий приоритет
        if slack >= 0:
            urgency_term = 1.40 / (1.0 + slack / max(est_delay, 30.0))
        else:
            urgency_term = 0.25
        # Старение по времени ожидания (защита от голодания)
        aging_term = 0.75 * min(2.0, wait / 120.0)
        # Поощрение за накопленные кредиты уступок
        credit_term = 0.45 * min(1.5, 0.35 * cred)

        total = (fairness_term + urgency_term + aging_term + credit_term) * rep_w
        return (feasible_tier, total, -c["t0"], c["id"])

    winner = max(candidates, key=score)
    return winner["id"]


def _arbitrate_nash(candidates, class_shares, ledger, sanctions,
                    est_delay, starvation_wait):
    """Арбитраж Нэша: выбирает заявку, передача ресурса которой максимизирует
    произведение приростов полезности всех участников конфликта относительно
    точки разногласия U_conflict = 0.10.
    """
    u_conflict = 0.10

    def u_now(c):
        share = class_shares.get(c["cls"], 0.5)
        if c["slack"] >= 0:
            return 1.0 + 0.35 * (1.0 - share) + 0.20 * min(1.5, c["wait"] / 120.0)
        # уже просроченная заявка: полезность ниже, но растёт при сильном голодании
        return 0.42 + (0.35 if c["wait"] >= starvation_wait else 0.0)

    def u_defer(c):
        if c["slack"] < 0:
            return 0.28
        if c["slack"] >= est_delay:
            # откладывание сохраняет соблюдение срока — почти без потерь (Парето)
            return 0.90
        # откладывание срывает срок
        deficit = est_delay - c["slack"]
        return max(0.16, 0.55 * math.exp(-deficit / max(est_delay, 30.0)))

    best_id = None
    best_log_prod = -1e18
    for pick in candidates:
        log_prod = 0.0
        for other in candidates:
            cls = other["cls"]
            u = u_now(other) if other["id"] == pick["id"] else u_defer(other)
            w = ledger.weight(cls, sanctions) * (1.0 + 0.12 * min(4.0, ledger.credit(cls)))
            log_prod += w * math.log(max(1e-6, u - u_conflict))
        # мягкий эгалитарный тай-брейкер по отстающему классу
        tie = (log_prod, 1.0 - class_shares.get(pick["cls"], 0.5), -pick["t0"])
        if best_id is None or tie > best_log_prod:
            best_id = pick["id"]
            best_log_prod = tie
    return best_id
