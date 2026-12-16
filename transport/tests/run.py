"""Two real vSomeIP processes, opaque binary payloads, replay, then provider restart."""

import os
import queue
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path


class Peer:
    def __init__(self, stack, binary, role, config):
        self.role = role
        self.output = queue.Queue()
        self.seen = []
        env = dict(os.environ, VSOMEIP_CONFIGURATION=str(config))
        self.p = subprocess.Popen([binary, role], text=True, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, env=env)
        stack.callback(self.close)
        threading.Thread(target=self._read, daemon=True).start()
        self.wait("started")

    def _read(self):
        for line in self.p.stdout:
            self.output.put(line.rstrip())
        self.output.put(None)

    def wait(self, what, count=1):
        while self.seen.count(what) < count:
            try:
                line = self.output.get(timeout=10)
            except queue.Empty:
                raise RuntimeError(f"{self.role} timeout waiting for {what}: {self.seen}") from None
            if line is None:
                raise RuntimeError(f"{self.role} exited waiting for {what}: {self.seen}")
            self.seen.append(line)

    def stop(self):
        self.p.stdin.write("stop\n")
        self.p.stdin.flush()
        if self.p.wait(timeout=5) != 0:
            raise RuntimeError(f"{self.role} failed: {self.seen}")
        while True:
            line = self.output.get(timeout=2)
            if line is None:
                break
            self.seen.append(line)

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(timeout=3)
        self.p.stdin.close()
        self.p.stdout.close()


def check(binary, config, provider_first):
    with ExitStack() as stack:
        def start(role):
            return Peer(stack, binary, role, config)

        if provider_first:
            provider = start("first")
            receiver = start("receive")
        else:
            receiver = start("receive")
            provider = start("first")
        provider.wait("sent")
        receiver.wait("ack")
        receiver.wait("first", 2)
        provider.stop()
        provider = start("second")
        provider.wait("sent")
        receiver.wait("second", 2)
        provider.stop()
        receiver.stop()
        events = [line for line in receiver.seen if line in ("first", "second")]
        if events != ["first", "first", "second", "second"]:
            raise RuntimeError(f"wrong delivery order/count: {receiver.seen}")
        print(f"provider_first={provider_first} delivered={events}")


if __name__ == "__main__":
    exe, profile = sys.argv[1], Path(sys.argv[2]).resolve(strict=True)
    for order in (False, True):
        check(exe, profile, order)
