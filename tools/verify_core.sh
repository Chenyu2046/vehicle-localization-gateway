#!/usr/bin/env bash
# Portable policy unit tests; Linux additionally tests bounded audit I/O and HTTP.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-"$root/build-core"}
mode=${2:-none}
case "$mode" in
  none) flags= ;;
  address-undefined) flags="-fsanitize=address,undefined -fno-omit-frame-pointer -g1" ;;
  thread) flags="-fsanitize=thread -fno-omit-frame-pointer -g1" ;;
  *) echo "usage: bash tools/verify_core.sh BUILD_DIR {none|address-undefined|thread}" >&2; exit 2 ;;
esac
cmake_bin=${CMAKE_COMMAND:-cmake}
ctest_bin=${CTEST_COMMAND:-ctest}
"$cmake_bin" -S "$root" -B "$out" -DVLG_FULL_STACK=OFF -DBUILD_TESTING=ON \
  -DCMAKE_BUILD_TYPE=Debug "-DCMAKE_CXX_FLAGS=$flags"
"$cmake_bin" --build "$out" --parallel "${JOBS:-2}"
# Sanitizers must fail the job, not just print diagnostics.
ASAN_OPTIONS=detect_leaks=1:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
  TSAN_OPTIONS=halt_on_error=1 "$ctest_bin" --test-dir "$out" --output-on-failure
