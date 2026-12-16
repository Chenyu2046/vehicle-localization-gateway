"""Opt-in two-router smoke test. No Docker image is pulled or published."""
import argparse
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRANSPORT = HERE.parents[1]
SUBNET = "fd42:4500:64:32::/64"
PROVIDER = "fd42:4500:64:32::2"
GATEWAY = "fd42:4500:64:32::3"


def profile(gateway, gnss=False):
    local = json.loads((TRANSPORT / "config/local.json").read_text())
    role = "vlg-gateway" if gateway else "vlg-provider"
    service, = local["services"]
    service["reliable"] = {"port": "50000", "enable-magic-cookies": "false"}
    return {
        "network": role, "routing": role, "prefix": "64",
        # ULA unicast is not link-local. A zone ID would make the SD self-
        # filter compare unequal to the kernel's zone-free sender address.
        "unicast": GATEWAY if gateway else PROVIDER,
        "applications": [a for a in local["applications"] if a["name"] == role],
        "logging": {"level": "warning", "console": "false" if gnss else "true", "dlt": "false"},
        # No service address or port is given to the receiver.
        "services": [] if gateway else [service],
        "service-discovery": {
            "enable": "true", "protocol": "udp", "port": "30490",
            "multicast": "ff02::114%@INDEX@", "ttl": "3",
            "initial_delay_min": "10", "initial_delay_max": "30",
            "repetitions_base_delay": "50", "repetitions_max": "3",
            "cyclic_offer_delay": "500", "request_response_delay": "50",
        },
    }


def prepare(work, prefix):
    env = os.environ.copy()
    for key, value in (("CMAKE_PREFIX_PATH", prefix), ("LD_LIBRARY_PATH", prefix / "lib")):
        env[key] = os.pathsep.join(filter(None, [str(value), env.get(key)]))
    build, root = work / "build", work / "image/root"
    (root / "runtime").mkdir(parents=True)
    subprocess.run(["cmake", "-S", TRANSPORT, "-B", build, "-G", "Ninja",
                    "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_TESTING=ON"], env=env, check=True)
    subprocess.run(["cmake", "--build", build, "--target", "vlg_transport_probe", "-j2"],
                   env=env, check=True)
    shutil.copy2(build / "vlg_transport_probe", root / "receiver")
    subprocess.run(["c++", "-std=c++17", "-pthread", "-I", build, "-I", prefix / "include",
                    "-I", TRANSPORT.parent / "include", "-I", TRANSPORT.parent / "src",
                    HERE / "fixture.cpp", "-L", prefix / "lib", "-lvsomeip3", "-o", root / "fixture"],
                   env=env, check=True)
    for gateway in (False, True):
        filename = "gateway.in" if gateway else "provider.in"
        (root / filename).write_text(json.dumps(profile(gateway)), encoding="utf-8")
    # Only the two test executables, their runtime dependencies, the two
    # dynamically loaded COVESA plugins and fixed profiles enter the image.
    targets = [root / "fixture", root / "receiver"]
    for name in ("libvsomeip3-cfg.so.3", "libvsomeip3-sd.so.3"):
        target = root / "runtime" / name
        shutil.copy2(prefix / "lib" / name, target)
        targets.append(target)
    for target in targets:
        for line in subprocess.check_output(["ldd", target], text=True, env=env).splitlines():
            if "not found" in line:
                raise RuntimeError(line)
            parts = line.strip().split()
            if "=>" in parts:
                source, dest = Path(parts[2]), root / "runtime" / parts[0]
            elif parts and parts[0].startswith("/"):
                source, dest = Path(parts[0]), root / parts[0].lstrip("/")
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(source, dest)
    (work / "image/Dockerfile").write_text(
        'FROM scratch\nCOPY root/ /\nENV LD_LIBRARY_PATH=/runtime\n'
        'USER 65534:65534\nENTRYPOINT ["/fixture"]\n', encoding="utf-8")
    print("Prepared scratch image context. No network test has run yet.", flush=True)


def run(work):
    spec = importlib.util.spec_from_file_location("vlg_probe", HERE.parent / "run.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    name = "vlg-wire-" + secrets.token_hex(6)
    launcher = work / "launch"
    launcher.write_text(f"""#!/bin/sh
set -eu
case "$1" in
  receive) addr={GATEWAY};;
  first|second) addr={PROVIDER};;
  *) exit 2;;
esac
exec docker run --rm --pull=never -i --network {name} --ip6 "$addr" \\
  --name "{name}-$1" --cap-drop ALL --security-opt no-new-privileges \\
  --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777 {name} "$1"
""", encoding="utf-8")
    launcher.chmod(0o700)
    subprocess.run(["docker", "build", "--network=none", "--pull=false", "-t", name,
                    work / "image"], check=True, timeout=90)
    network_created = False
    try:
        subprocess.run(["docker", "network", "create", "--internal", "--ipv6",
                        "--subnet", SUBNET, name], check=True, timeout=30)
        network_created = True
        for provider_first in (False, True):
            _, _, events = probe.check(str(launcher), os.environ.copy(), provider_first, abrupt=False)
            print(f"two-router provider_first={provider_first} events={events}", flush=True)
    finally:
        if network_created:
            # Only this invocation's randomly named resources; a failed test
            # may have killed the local Docker client before the container.
            for role in ("receive", "first", "second"):
                subprocess.run(["docker", "rm", "-f", f"{name}-{role}"], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            subprocess.run(["docker", "network", "rm", name], check=True, timeout=15)
        subprocess.run(["docker", "image", "rm", name], check=True, timeout=15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="?", type=Path, help="private install of pinned COVESA vSomeIP 3.5.11")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true", help="compile and stage without Docker")
    mode.add_argument("--profile", choices=("provider", "gateway"), help="emit only the matching GNSS profile")
    args = parser.parse_args()
    if args.profile:
        if args.prefix:
            parser.error("--profile does not need an install prefix")
        print(json.dumps(profile(args.profile == "gateway", gnss=True), indent=2))
        parser.exit()
    if not args.prefix:
        parser.error("provide the vSomeIP install prefix (or --profile)")
    with tempfile.TemporaryDirectory(prefix="vlg-wire-") as folder:
        tmp = Path(folder)
        prepare(tmp, args.prefix.resolve(strict=True))
        if not args.prepare_only:
            run(tmp)
