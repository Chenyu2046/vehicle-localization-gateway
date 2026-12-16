#!/usr/bin/env bash
# Install COVESA vSomeIP into a private prefix without sudo or system writes.
# Requires git, CMake, Ninja, pkg-config, C++17 and Boost headers + libraries.
set -euo pipefail
if [[ $# -ne 1 || -z "$1" ]]; then
  echo "usage: bash $0 INSTALL_PREFIX" >&2
  exit 2
fi
mkdir -p "$1"
prefix=$(cd "$1" && pwd -P)
version=3.5.11
commit=f58ba578c8c04e02dcf08d3ebcb9a71ca1e203ea
work=$(mktemp -d "${TMPDIR:-/tmp}/vlg-vsomeip.XXXXXXXX")
echo "vSomeIP build directory: $work"
git clone --depth 1 --branch "$version" https://github.com/COVESA/vsomeip.git "$work/src"
test "$(git -C "$work/src" rev-parse HEAD)" = "$commit" || {
  echo "COVESA tag $version changed; expected $commit" >&2
  exit 1
}
cmake -S "$work/src" -B "$work/build" -G Ninja \
  -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_FLAGS_RELEASE="-O1 -g0 -DNDEBUG -Wno-error" \
  -DCMAKE_C_FLAGS_RELEASE="-O1 -g0 -DNDEBUG -Wno-error" \
  -DDISABLE_DLT=ON -DENABLE_SIGNAL_HANDLING=OFF
cmake --build "$work/build" --parallel "${CMAKE_BUILD_PARALLEL_LEVEL:-2}"
cmake --install "$work/build"
echo "Installed $commit under $prefix. Add $prefix to CMAKE_PREFIX_PATH and $prefix/lib to LD_LIBRARY_PATH."
