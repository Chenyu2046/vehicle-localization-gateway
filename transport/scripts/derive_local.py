"""Derive a loopback-only vSomeIP deployment from the pinned azu-lab example."""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "third_party/azu-lab/string"


def derive():
    # The server example's HelloWorld IDs conflict with its GNSS deployment.
    # Preserve the event/group shape but bind it to the actual GNSS IDs.
    source = json.loads((SOURCE / "vsomeip-server.json.in").read_text(encoding="utf-8"))
    deployment = (SOURCE / "gnss.fdepl").read_text(encoding="utf-8")

    def identifier(field):
        values = re.findall(rf"SomeIp{field}\s*=\s*{{?\s*(\d+)", deployment)
        if len(values) != 1:
            raise ValueError(f"expected one {field} in the GNSS deployment")
        return values[0]

    service, = source["services"]
    event, = service["events"]
    group, = service["eventgroups"]
    service["service"] = identifier("ServiceID")
    service["instance"] = identifier("InstanceID")
    event["event"] = identifier("EventID")
    group["eventgroup"] = identifier("EventGroups")
    group["events"] = [event["event"]]
    # Do not bind either of the reference ECU's external service ports.
    del service["reliable"], service["unreliable"]

    local = "127.0.0.1"
    return {
        "network": "vlg-local", "unicast": local, "netmask": "255.0.0.0",
        "logging": {"level": "error", "console": "false", "file": {"enable": "false"}, "dlt": "false"},
        "applications": [
            {"name": "vlg-gateway", "id": "0x4501", "threads": "2", "max_dispatchers": "0"},
            {"name": "vlg-provider", "id": "0x4502", "threads": "2", "max_dispatchers": "0"},
        ],
        "services": [service],
        "routing": {
            "host": {"name": "vlg-provider", "unicast": local, "port": "31450"},
            "guests": {"unicast": local, "ports": [{"first": "31452", "last": "31550"}]},
        },
        "service-discovery": {"enable": "false"},
        "device": "lo",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the shipped profile has drifted")
    args = parser.parse_args()
    expected = derive()
    if args.check:
        if json.loads((ROOT / "config/local.json").read_text(encoding="utf-8")) != expected:
            raise SystemExit("local profile drift: python3 transport/scripts/derive_local.py > transport/config/local.json")
    else:
        print(json.dumps(expected, indent=2))
