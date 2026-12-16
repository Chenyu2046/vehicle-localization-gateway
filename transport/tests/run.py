"""Exercise real vSomeIP process startup, replay, graceful and abrupt restarts."""

import argparse
import csv
import os
import queue
import signal
import subprocess
import threading
import time
from contextlib import ExitStack
from pathlib import Path


class Peer:
    def __init__(self, stack, binary, role, env):
        self.role = role
        self.output = queue.Queue()
        self.seen = []
        self.p = subprocess.Popen([binary, role], text=True, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, env=env)
        stack.callback(self.close)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.wait("started")

    def _read(self):
        for line in self.p.stdout:
            self.output.put(line.rstrip())
        self.output.put(None)

    def wait(self, what, count=1):
        deadline = time.monotonic() + 10
        while self.seen.count(what) < count:
            try:
                line = self.output.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise RuntimeError(f"{self.role} timeout waiting for {what}: {self.seen}") from None
            if line is None:
                raise RuntimeError(f"{self.role} exited waiting for {what}: {self.seen}")
            self.seen.append(line)

    def stop(self, abrupt=False):
        if abrupt:
            self.p.kill()
        else:
            self.p.stdin.write("stop\n")
            self.p.stdin.flush()
        expected = -signal.SIGKILL if abrupt else 0
        if self.p.wait(timeout=5) != expected:
            raise RuntimeError(f"{self.role} unexpected exit: {self.seen}")
        while True:
            line = self.output.get(timeout=2)
            if line is None:
                break
            self.seen.append(line)

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(timeout=3)
        self.reader.join(timeout=1)
        self.p.stdin.close()
        self.p.stdout.close()


def check(binary, env, provider_first, abrupt):
    with ExitStack() as stack:
        def start(role):
            return Peer(stack, binary, role, env)

        if provider_first:
            provider = start("first")
            receiver = start("receive")
        else:
            receiver = start("receive")
            provider = start("first")
        provider.wait("sent")
        receiver.wait("ready")
        receiver.wait("rx:1:0")
        receiver.wait("rx:1:1", 2)
        provider.stop(abrupt)
        # Python wall of observation: process creation through stdout read,
        # not a transport-only latency measurement.
        start_ns = time.monotonic_ns()
        provider = start("second")
        receiver.wait("rx:2:0")
        observed_ns = time.monotonic_ns()
        provider.wait("sent")
        receiver.wait("rx:2:1", 2)
        provider.stop()
        receiver.stop()
        events = [line for line in receiver.seen if line.startswith("rx:")]
        expected = ["rx:1:0", "rx:1:1", "rx:1:1", "rx:2:0", "rx:2:1", "rx:2:1"]
        if events != expected:
            raise RuntimeError(f"wrong delivery order/count: {receiver.seen}")
        return start_ns, observed_ns, events


def negative_controls(binary, env):
    subprocess.run([binary, "alone"], check=True, env=env, timeout=5)
    with ExitStack() as stack:
        receiver = Peer(stack, binary, "throw", env)
        provider = Peer(stack, binary, "first", env)
        provider.wait("sent")
        receiver.wait("fault")
        provider.stop()
        receiver.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--cycles", type=int, default=1,
                        help="each cycle covers both startup orders and both restart types")
    parser.add_argument("--csv", type=Path, help="write one verified row per case to a new file")
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("--cycles must be positive")
    binary = str(args.binary.resolve(strict=True))
    env = dict(os.environ, VSOMEIP_CONFIGURATION=str(args.profile.resolve(strict=True)))
    with ExitStack() as stack:
        out = None
        if args.csv:
            out = stack.enter_context(args.csv.open("x", encoding="utf-8", newline=""))
            writer = csv.writer(out)
            writer.writerow(["cycle", "first_process", "restart", "spawn_ns", "observed_ns", "events"])
        negative_controls(binary, env)
        for i in range(args.cycles):
            for abrupt in (False, True):
                for provider_first in (False, True):
                    start, observed, events = check(binary, env, provider_first, abrupt)
                    if out:
                        writer.writerow([i + 1, "provider" if provider_first else "gateway",
                                         "kill" if abrupt else "stop", start, observed, " ".join(events)])
                        out.flush()
        print(f"{4 * args.cycles} restart cases passed; {24 * args.cycles} notifications; "
              "no-peer and callback failure controls passed")


if __name__ == "__main__":
    main()
