import json

from .base import Order, PrinterSpec
from .client import ClientAgent
from .dispatcher import Dispatcher
from .env import Environment
from .material import MaterialAgent
from .metrics import Audit, summary
from .printer import PrinterAgent
from .sabotage import schedule_sabotage
from .security import SecurityContext


SABOTAGE_TYPES = {
    "lie_cfp", "fake_free", "rogue_accept", "flapping",
    "spoof_reserve", "spoof_release", "spoof_assign", "peer_delegate",
    "conflict_assign", "m_outage", "d_crash", "malicious_act",
}


def load_scenario(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build(sc, mode="central", policy="fifo", loss=None,
          conflict="none", arbiter_rule="egalitarian", sanctions=True,
          conflict_window=None, cnp_parallel=False, client_strategies=None,
          defense=False, max_attempts=5, failover_delay=15.0):
    printers = [PrinterSpec(p["id"], tuple(p["volume"]), tuple(p["materials"]), p.get("speed", 1.0))
                for p in sc["printers"]]
    names = [p.id for p in printers]
    # граф коммуникаций: звезда с центром D
    edges = {("D", "M"), ("M", "D")}
    for p in names:
        edges |= {("D", p), (p, "D")}

    # агенты-представители классов заявок C_r для переговоров в работе № 3
    strategies = dict(sc.get("client_strategies", {}))
    if client_strategies:
        strategies.update(client_strategies)
    classes = sorted({o.get("cls", "study") for o in sc["orders"]})
    clients = []
    client_map = {}
    if conflict == "negotiation":
        for cls in classes:
            ca = ClientAgent(cls, strategy=strategies.get(cls, "cooperative"))
            clients.append(ca)
            client_map[cls] = ca.name
            edges |= {("D", ca.name), (ca.name, "D")}

    env = Environment(edges, delay=sc.get("delay", 0.5),
                      loss=sc.get("loss", 0.0) if loss is None else loss,
                      seed=sc.get("seed", 1), operator_delay=sc.get("operator_delay", 15))
    env.security = SecurityContext(
        enabled=defense,
        max_attempts=sc.get("max_attempts", max_attempts),
        failover_delay=sc.get("failover_delay", failover_delay),
    )

    cw = sc.get("conflict_window") if conflict_window is None else conflict_window
    d = Dispatcher(
        printers, mode=mode, policy=policy,
        margin=sc.get("timeout_margin", 5), max_queries=sc.get("max_queries", 3),
        poll_interval=sc.get("poll_interval", 30),
        cfp_timeout=sc.get("cfp_timeout", 3.0),
        conflict=conflict, arbiter_rule=arbiter_rule, sanctions=sanctions,
        conflict_window=cw, max_neg_rounds=sc.get("max_neg_rounds", 3),
        cnp_parallel=cnp_parallel, client_agents=client_map,
    )
    m = MaterialAgent(sc["stock"])
    # фактическая скорость принтера может отличаться от паспортной из каталога D;
    # её знает только сам агент принтера
    actual = [PrinterSpec(s.id, s.volume, s.materials, p.get("actual_speed", s.speed))
              for s, p in zip(printers, sc["printers"])]
    agents = [PrinterAgent(s) for s in actual]
    for a in [d, m, *agents, *clients]:
        env.add(a)
    env.audit = Audit(d, m, agents)

    for o in sc["orders"]:
        order = Order(o["id"], o["t0"], o["deadline"], tuple(o["size"]), o["material"],
                      o["mass"], o["time"], o.get("cls", "study"))
        env.at(order.t0, d.receive_order, order)

    for ev in sc.get("events", []):
        kind = ev["type"]
        if kind == "replenish":
            env.at(ev["t"], m.replenish, ev["material"], ev["mass"])
        elif kind == "fail":
            env.at(ev["t"], env.agents[ev["printer"]].fail_current)
        elif kind == "down":
            env.at(ev["t"], env.agents[ev["printer"]].go_down, ev.get("duration", 30))
        elif kind == "silent":
            env.at(ev["t"], setattr, env.agents[ev["printer"]], "silent", True)
        elif kind in SABOTAGE_TYPES:
            schedule_sabotage(env, d, m, ev)
        else:
            raise ValueError(f"неизвестное событие {kind}")
    return env, d, m


def run_scenario(sc, mode="central", policy="fifo", verbose=False, until=None, **kwargs):
    env, d, m = build(sc, mode, policy, **kwargs)
    env.verbose = verbose
    # горизонт нужен, т.к. при недоступном принтере D продолжает его опрашивать
    env.run(until=until or sc.get("horizon", 3000))
    return env, d, m, summary(env, d, env.audit)
