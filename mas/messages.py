from dataclasses import dataclass, field
from itertools import count

# перформативы (по образцу FIPA-ACL)
REQUEST = "REQUEST"
AGREE = "AGREE"
REFUSE = "REFUSE"
INFORM = "INFORM"
QUERY = "QUERY"
CFP = "CFP"
PROPOSE = "PROPOSE"
ACCEPT_PROPOSAL = "ACCEPT-PROPOSAL"
REJECT_PROPOSAL = "REJECT-PROPOSAL"

_ids = count(1)


@dataclass
class Message:
    perf: str
    act: str
    sender: str
    receiver: str
    data: dict = field(default_factory=dict)
    time: float = 0.0
    msg_id: int = field(default_factory=lambda: next(_ids))
    auth: str = None

    def reply(self, perf, act=None, **data):
        return Message(perf, act or self.act, self.receiver, self.sender, data)

    def __str__(self):
        args = ", ".join(f"{k}={getattr(v, 'id', v)}" for k, v in self.data.items())
        return f"{self.sender} -> {self.receiver} {self.perf} {self.act}({args})"
