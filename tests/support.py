import unittest

from guide.engine import Engine


class SimCase(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        self.addCleanup(self.engine.close)

    def send(self, cmd, **kwargs):
        return self.engine.dispatch({"cmd": cmd, **kwargs})

    def say(self, text, **kwargs):
        return self.send("say", text=text, **kwargs)

    def tick(self, t=1, **kwargs):
        return self.send("tick", seconds=t, **kwargs)

    @property
    def state(self):
        return self.engine.snapshot()["state"]

    @property
    def tickets(self):
        return self.engine.snapshot()["tickets"]

    def start(self):
        self.assertEqual(self.say("带我去服饰区")["kind"], "proposal")
        r = self.say("确认")
        self.assertEqual(r["kind"], "start")
        return r["task"]

    def fault(self, name, active=True):
        return self.send("fault", name=name, active=active)

    def publish(self, bundle, base=1):
        return self.send("publish", bundle=bundle, base=base)
