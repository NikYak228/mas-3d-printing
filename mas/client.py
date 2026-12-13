from .base import Agent
from .messages import Message, PROPOSE, INFORM, ACCEPT_PROPOSAL


class ClientAgent(Agent):
    """Агент-представитель класса заявок C_r (учебные, исследовательские, дипломные и др.).

    В работе № 3 моделирует локальные интересы своей группы пользователей при
    конкуренции за дефицитный пластик или принтер. Общается только с диспетчером D.
    """

    def __init__(self, cls_name, dispatcher="D", strategy="cooperative",
                 discount=0.75, base_threshold=0.38):
        super().__init__(f"C_{cls_name}")
        self.cls_name = cls_name
        self.dispatcher = dispatcher
        self.strategy = strategy          # "cooperative" | "egoistic"
        self.discount = discount          # коэффициент дисконтирования по раундам (Рубинштейн)
        self.base_threshold = base_threshold
        self.concessions = 0
        self.claims = 0
        self.wins = 0

    def _local_loss(self, item, est_delay):
        """Оценка локальных потерь от откладывания заявки на est_delay минут."""
        slack = item["slack"]
        wait = item["wait"]
        if slack < 0:
            # заявка уже просрочена: умеренные потери от дальнейшего ожидания,
            # но не перевешивают спасение ещё успевающей заявки
            return 0.22 + 0.12 * min(2.0, wait / 120.0)
        if slack < est_delay:
            # откладывание приведёт к срыву срока — критическая потеря
            tightness = 1.0 - max(0.0, slack) / max(est_delay, 1.0)
            return 0.85 + 0.35 * tightness + 0.20 * min(1.5, wait / 120.0)
        # после откладывания заявка всё ещё успевает к сроку — безопасная уступка
        margin = slack - est_delay
        return max(0.05, 0.35 / (1.0 + margin / max(est_delay, 20.0)))

    def on_negotiate(self, msg):
        """Ответ на предложение медиатора D урегулировать конфликт в раунде."""
        if msg.sender != self.dispatcher:
            return
        d = msg.data
        cid = d["conflict_id"]
        rnd = d["round"]
        est_delay = d["est_delay"]
        own = d["own_orders"]
        others = d["other_orders"]
        credits = d["credits"]

        # выбираем наиболее чувствительную к задержке собственную заявку
        best = max(own, key=lambda it: self._local_loss(it, est_delay))
        true_loss = self._local_loss(best, est_delay)

        if self.strategy == "egoistic":
            # эгоистичный агент никогда не уступает и завышает срочность
            self.claims += 1
            claimed = max(true_loss, 1.65)
            self.send(Message(PROPOSE, "claim", self.name, self.dispatcher, {
                "conflict_id": cid, "round": rnd, "order": best["id"],
                "cls": self.cls_name, "loss": round(claimed, 3),
                "true_loss": round(true_loss, 3),
            }))
            return

        # кооперативная стратегия: пороговая уступка с дисконтированием по раундам
        threshold = self.base_threshold / (self.discount ** (rnd - 1))
        own_cred = credits.get(self.cls_name, 0.0)
        max_other_cred = max((credits.get(o["cls"], 0.0) for o in others), default=0.0)
        # если у оппонента больше кредитов доверия — готовы уступить чуть охотнее
        if max_other_cred > own_cred + 0.5:
            threshold *= 1.25

        # безопасная уступка, если собственная заявка выдержит задержку,
        # а у кого-то из оппонентов ситуация острее
        other_urgent = any(0 <= o["slack"] < est_delay for o in others)
        can_safely_yield = best["slack"] >= est_delay
        doomed_while_other_feasible = best["slack"] < 0 and any(o["slack"] >= 0 for o in others)

        should_concede = (
            (can_safely_yield and other_urgent)
            or doomed_while_other_feasible
            or (true_loss <= threshold and any(
                self._local_loss(o, est_delay) > true_loss + 0.08 for o in others))
        )

        if should_concede:
            self.concessions += 1
            self.send(Message(ACCEPT_PROPOSAL, "concede", self.name, self.dispatcher, {
                "conflict_id": cid, "round": rnd, "order": best["id"],
                "cls": self.cls_name, "loss": round(true_loss, 3),
            }))
        else:
            self.claims += 1
            self.send(Message(PROPOSE, "claim", self.name, self.dispatcher, {
                "conflict_id": cid, "round": rnd, "order": best["id"],
                "cls": self.cls_name, "loss": round(true_loss, 3),
                "true_loss": round(true_loss, 3),
            }))

    def on_arbitrate(self, msg):
        """Получение итогового решения арбитра/медиатора."""
        if msg.sender != self.dispatcher:
            return
        if msg.data.get("winner_cls") == self.cls_name:
            self.wins += 1
