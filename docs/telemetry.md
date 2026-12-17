# 同机多流遥测模式

[查看压测结果、负对照和适用边界](telemetry_results.md)。

原有的模拟 GNSS → SOME/IP → ROS 2 路径仍独立构建和验证。新入口 `vlg_telemetry` 在同一台 Linux 上接收采集适配器发来的标量（例如 ROS 2 机器人的里程计速度、工业边缘节点的温度），给每一路独立配置时效，再输出 JSONL，供本机日志平台或适配器消费。两条应用路径复用同一份元数据时效规则，不复用 GNSS 经纬度格式。

```sh
cmake -S . -B build-core -DVLG_FULL_STACK=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build build-core -j2
(cd build-core && ctest --output-on-failure)
# 跑同机 UDP 的完整可复现正、反对照：
python3 tests/check_telemetry_udp.py ./build-core/vlg_telemetry --out telemetry-smoke.jsonl
```

## 接口

手动运行 `./build-core/vlg_telemetry 9900 odom_speed:500 oven_temp:2500`。仅绑定 IPv4 回环 `127.0.0.1`；端口 `0` 让系统分配端口，第一行 JSON 会报告实际值。必须预注册 1–32 路，且 TTL 为 1–10,000 ms。每条 UDP 数据报不超过 192 字节，不加换行，格式：

```text
VTL1 <stream> <epoch> <sequence> <captured_ns> <value>
```

`captured_ns` 必须是**实际采样时**记录的同主机 Linux 单调时钟（Python `time.monotonic_ns()`、仓库 C++ `vlg::mono_ns()`）；缓存重发沿用时间戳、启动代次和采样序号。一条流由一个可信采集者负责，启动代次必须严格递增，同代序号递增。两路可以同时使用相同序号和代次，不会互相干扰。数值需要有限，单位由适配器约定（例如 `odom_speed` 为 m/s、`oven_temp` 为 °C）。

输出是每行一个 JSON 对象。采纳的样本为 `type: sample`；健康事件为 `type: health`，状态是 `waiting`、`valid` 或 `stale`；`type: reject` 记录拒收原因。即使完全收不到新包，也独立检查超时。同值的新样本正常通过，冻结重发不会延长有效期。TTL 约束的是可接纳的数据年龄，不是告警 SLA：完全空闲时约每 10 ms 轮询一次，调度和输出阻塞还可能增加告警延迟。先用拒收事件定位协议、代次、时间问题，再用健康事件判断一路是否断更。

## 在受控突发下调整 UDP 接收缓冲

默认沿用 Linux socket 设置。若知道输入存在短时间积压，可给单个 socket 指定请求值，例如：

```sh
VLG_TELEMETRY_RX_KIB=512 ./build-core/vlg_telemetry 9900 odom_speed:500 oven_temp:2500
```

仅接受 `0`（默认）或 `64–1024` KiB。启动的 `ready` 行报告 `udp_rx_buffer_bytes`，这是 Linux 返回的生效值，不必等于请求值。本进程不更改系统级参数。更大缓冲可以减少突发丢包，也会允许更多数据在队列中等待；采样时效仍按原始采样时间判定，不会因缓冲增大而放宽。只有在压力路径与错误预算明确时再调整。

```sh
python3 tools/check_telemetry_rx_buffer.py ./build-core/vlg_telemetry --out rx-compare --repeats 5
```

对照仅启动本地合成接收进程，并用受控暂停模拟未调度时的输入积压。正常应用不会被脚本暂停。复跑时请看实际的 socket 缓冲和暂停时长，不把某一云机的包数当跨机器规格。

## 当作 C++ SDK 使用

`cmake --install build-core --prefix /your/install/prefix` 安装核心头文件和 CMake 配置。其他 C++ 工程通过 `find_package(vlg 0.1 CONFIG REQUIRED)`、`target_link_libraries(your_target PRIVATE vlg::core)` 引入（在配置时把安装目录加入 `CMAKE_PREFIX_PATH`），无需 ROS 2、vSomeIP 或本目录源码。每个来源维护独立的 `vlg::TimelineGate`；自有协议只负责解析出采样时间、序号和代次。CTest 会移动安装目录后再构建仓库外消费者，防止只能依赖源码目录使用。

## 不保证什么

这是同机适配接口，不是原生 MQTT/OPC UA/工业现场总线，也不读真车或实机机器人。没有跨主机时钟同步、身份认证、持久水位或 UDP 重传保证；多个不互信的租户不能共用这个入口。各流独立的是时效策略和状态，UDP 接收队列、执行线程和输出都共享，不保证带宽隔离。消费者应持续读 stdout；若把输出连接到不读的管道，进程可能被 I/O 背压拖住。C++ JSONL 字段 `at_ns` 是网关判断时刻，不是下游实际使用时刻。
