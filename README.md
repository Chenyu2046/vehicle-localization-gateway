# Vehicle Localization Gateway

这是一套 C++17 定位数据网关：从多个 SOME/IP 定位源收数据，把仍可用的定位发到 ROS 2。定位服务在线不等于位置还新；备源在线也不等于可以安全切回主源。

- **接入**：按配置区分服务、实例和事件。主、备可以使用相同的源序号，彼此不会被误判成旧包。
- **转发**：每路独立判断采样时效。主源冻结、静默或退出时可以转到有效备源；主源恢复后先观察，再切回。没有有效源就报陈旧，不造一条“新位置”。
- **调度**：可对照共享 FIFO 和分通道最新值槽，看高频遥测是否挤占关键定位。限频、被新样本替换和真正过期分别记账。
- **下游**：业务订阅标准 NavSatFix，健康单独订阅；研究侧可另订 VLG2 查看来源。DDS 已交付和应用真正使用是两个指标。
- **验证**：真实 vSomeIP、Fast DDS、独立发送/订阅进程，模拟 GNSS 输入；故障、压力和严格审计的原始 CSV 可以离线复算。不是实车、定位算法、汽车安全认证或完整 AUTOSAR 平台。

无配置时保留单源兼容路径；多路示例见 [deploy/routes.example.json](deploy/routes.example.json)，定位字段见 [NavSatFix](docs/navsatfix.md)。

## 本地复跑

在 Linux x86-64 Docker 环境，从仓库根目录运行：

```sh
docker build -f deploy/Dockerfile --build-arg JOBS=2 -t vlg:local .
bash deploy/verify.sh evidence 5
```

Docker 构建执行 C++/Python 测试，脚本运行成对的故障、压力、慢端使用时效对照，以及实际 ROS 健康状态订阅。输出目录须是新目录。运行限定 2 CPU 配额和 4 GiB 内存，不发布公网端口；容器仅使用内部回环及 DDS 共享内存。查看 `evidence` 中的 `summary.json`、每轮 `report.json`、CSV 和日志。

只验证纯 C++ 策略和报文编码：

```sh
cmake -S . -B build-core -DVLG_FULL_STACK=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build build-core -j2
ctest --test-dir build-core --output-on-failure
```

需要一次跑完多源故障、三档干扰、慢端、指标开销五组对照并离线复算时，见[架构全量验收](docs/experiments/qualification.md)。

## 可选：真正走 SOME/IP 网络路径

默认压测用本地路由。要验证标准 UDP SOME/IP-SD + TCP 接入，用同一镜像运行：

```sh
bash deploy/verify-network.sh evidence-wire
```

它会在同一主机创建两个隔离的 IPv6 容器，标准 vSomeIP 发送进程通过服务发现和 TCP 把样本送到实际网关，再由实际 ROS 2 订阅者读取。不会开放公网端口，也不把这个试验计入本地路径的吞吐和时延报告。

## 设计、边界与来源

- [链路和验收定义](docs/architecture.md) · [样本时效策略](docs/freshness.md) · [云端实测结果](docs/results.md) · [复跑和核验](docs/benchmark.md) · [春招面试口径](docs/interview.md)
- 参考 [埼玉大学 Azumi Lab 的 ROS 2 / AUTOSAR AP 网桥](https://github.com/azu-lab/ROS2_AUTOSARAP_Bridge_Converter/tree/40231ce)，直接在构建中读取其 GNSS 部署定义。随附代码及许可证见 `transport/third_party/azu-lab`；其余 vSomeIP 依赖固定到 COVESA 3.5.11 的提交。我们没有复用其占位字符串作定位数据，也不宣称与其 CommonAPI 应用载荷互通。
- 这是**模拟 GNSS、单机多进程**的验证台。当前 vSomeIP 路由是回环 TCP，DDS 压测用 Fast DDS 共享内存；不代表跨机器 SOME/IP SD、车规合规或完整 AUTOSAR AP。
