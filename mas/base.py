from dataclasses import dataclass


@dataclass
class Order:
    id: str
    t0: float
    deadline: float
    size: tuple       # габариты g
    material: str     # вид пластика k
    mass: float       # масса m, г
    time: float       # оценка времени печати на эталонном принтере, мин
    cls: str = "study"  # класс заказа r


@dataclass
class PrinterSpec:
    id: str
    volume: tuple
    materials: tuple
    speed: float = 1.0

    def fits(self, order):
        return (order.material in self.materials
                and all(a <= b for a, b in zip(sorted(order.size), sorted(self.volume))))

    def duration(self, order):
        return order.time / self.speed


class Agent:
    def __init__(self, name):
        self.name = name
        self.env = None

    def send(self, msg):
        if self.env.security and self.env.security.enabled and msg.perf == "REQUEST" and msg.sender == self.name:
            msg.auth = self.env.security.sign_msg(msg)
        self.env.send(msg)

    def on_message(self, msg):
        handler = getattr(self, "on_" + msg.act, None)
        if handler is None:
            self.env.log("warn", f"{self.name}: неизвестное действие {msg.act}")
            return
        handler(msg)
