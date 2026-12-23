#!/usr/bin/env bash
# Optional Docker-only SD/TCP check. This never joins a host network or publishes ports.
set -euo pipefail
cd "$(dirname "$0")"/..
out=${1:-wire-evidence}
if [[ -e "$out" ]]; then
    echo "Choose a fresh evidence directory: $out" >&2
    exit 2
fi
docker image inspect vlg:local >/dev/null
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd)
name="vlg-stack-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
image=0
network=0
cleanup() {
    status=$?
    trap - EXIT INT TERM
    set +e
    if (( network )); then
        for role in rx gnss-first gnss-second; do
            docker rm -f "$name-$role" >/dev/null 2>&1
        done
        docker network rm "$name" >/dev/null || status=1
    fi
    if (( image )); then
        docker image rm "$name" >/dev/null || status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker build --network=none --pull=false -t "$name" -f deploy/Dockerfile.network .
image=1
docker network create --internal --ipv6 --subnet fd42:4500:64:32::/64 "$name"
network=1
docker network inspect --format '{{.Internal}} {{.EnableIPv6}}' "$name" > "$out/network.txt"
grep -Fxq 'true true' "$out/network.txt"
for arm in passthrough gate; do
    dir="$out/$arm"
    mkdir "$dir"
    common=(--pull=never --init --network "$name" --read-only --shm-size 256m
            --tmpfs '/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777'
            --cap-drop ALL --security-opt no-new-privileges
            --user "$(id -u):$(id -g)" --mount "type=bind,source=$dir,target=/evidence")
    docker run -d "${common[@]}" --name "$name-rx" --ip6 fd42:4500:64:32::3 \
        "$name" python3 tools/network_stack.py --inside "$arm" >/dev/null
    # The receiver writes this marker only after both real applications are up
    # and the gateway has matched the fast reader in the same SHM namespace.
    deadline=$((SECONDS+25))
    until [[ -f "$dir/stack-ready" ]]; do
        if [[ $SECONDS -ge $deadline || $(timeout 5s docker inspect --format '{{.State.Running}}' "$name-rx") != true ]]; then
            docker logs "$name-rx" >&2
            exit 1
        fi
        sleep 0.1
    done
    for role in gnss-first gnss-second; do
        if [[ $role == gnss-first ]]; then
            stem=provider
        else
            stem=provider_restart
            sleep 0.35
        fi
        timeout -k 5s 25s docker run --rm "${common[@]}" --name "$name-$role" --ip6 fd42:4500:64:32::2 \
            --entrypoint python3 "$name" tools/wire_entry.py "$role" >"$dir/$stem.csv" 2>"$dir/$stem.log"
    done
    touch "$dir/senders-complete"
    status=$(timeout 15s docker wait "$name-rx")
    docker logs "$name-rx" > "$dir/stack.log" 2>&1
    if [[ $status != 0 ]]; then
        cat "$dir/stack.log" >&2
        exit 1
    fi
    docker rm "$name-rx" >/dev/null
done
python3 tools/network_stack.py --check "$out"
