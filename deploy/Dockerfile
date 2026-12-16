# The digest is the linux/amd64 ROS Humble (Ubuntu 22.04) image.
FROM ros:humble-ros-base-jammy@sha256:563e8d55945af6120d06e3744ab10e957fa82226851354e132cae234ef619f32
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ARG JOBS=2

# Use the Ubuntu archive only for the extra build tools. ROS is already in
# the pinned base image; a fresh build must not silently upgrade that stack.
RUN apt-get -o Dir::Etc::SourceParts=- update \
 && DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::SourceParts=- install -y --no-install-recommends \
    ca-certificates git build-essential cmake ninja-build pkg-config python3 \
    libboost-filesystem-dev libboost-system-dev libboost-thread-dev \
 && rm -rf /var/lib/apt/lists/*

# Check the immutable commit before invoking CMake, not just the mutable tag.
RUN git clone --depth 1 --branch 3.5.11 https://github.com/COVESA/vsomeip.git /tmp/vsomeip \
 && test "$(git -C /tmp/vsomeip rev-parse HEAD)" = f58ba578c8c04e02dcf08d3ebcb9a71ca1e203ea \
 && cmake -S /tmp/vsomeip -B /tmp/vsomeip-build -G Ninja \
    -DCMAKE_INSTALL_PREFIX=/opt/vsomeip -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_FLAGS_RELEASE="-O1 -g0 -DNDEBUG -Wno-error" \
    -DCMAKE_C_FLAGS_RELEASE="-O1 -g0 -DNDEBUG -Wno-error" \
    -DDISABLE_DLT=ON -DENABLE_SIGNAL_HANDLING=OFF -DBUILD_TESTING=OFF \
 && cmake --build /tmp/vsomeip-build --parallel "$JOBS" \
 && cmake --install /tmp/vsomeip-build \
 && echo /opt/vsomeip/lib > /etc/ld.so.conf.d/vsomeip.conf && ldconfig \
 && rm -rf /tmp/vsomeip /tmp/vsomeip-build

WORKDIR /opt/vlg
COPY CMakeLists.txt LICENSE ./
COPY include/ include/
COPY src/ src/
COPY transport/ transport/
COPY tests/ tests/
COPY tools/ tools/
COPY deploy/fastdds-shm.xml deploy/
ENV PYTHONDONTWRITEBYTECODE=1
RUN source /opt/ros/humble/setup.bash \
 && cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DVLG_FULL_STACK=ON \
    -DCMAKE_PREFIX_PATH=/opt/vsomeip -DBUILD_TESTING=ON \
 && cmake --build build --parallel "$JOBS" \
 && ctest --test-dir build --output-on-failure \
 && python3 -m unittest discover -s tests -v

# Preserve the base image's ROS entrypoint; no exposed ports or privileged IPC.
ENV HOME=/tmp
USER 10001:10001
CMD ["python3", "tools/benchmark.py", "--scenario", "smoke", "--repeats", "1", "--out", "/tmp/vlg-smoke"]
