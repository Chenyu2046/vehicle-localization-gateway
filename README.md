# Vehicle Localization Gateway

用 C++ 把模拟 GNSS 从 COVESA vSomeIP 转到 ROS 2 Humble / DDS。目标不是多接一种协议，而是验证：当上游还在发缓存时，下游能否识别早已停止更新的定位样本。

- 提供纯透传和带时效判断两种模式，用同一输入场景逐项对照。
- 同坐标的新样本正常通过；冻结缓存重复、旧代次迟到被计数并拦截。发送端退出并以新代次重启时，网关接受新序号。
- 网关只保留一条待发送样本，并用快、慢两个订阅进程观测背压与下游丢弃；对照慢端 DDS 队列深度 16 和 1，分别统计发送期与排空期。
- `/vlg/health` 让晚加入的订阅者也能看到最新状态：等待、有效或陈旧。快慢订阅者还分别记录 DDS 到达和应用使用时的判断，避免把“收到”当成“还能用”。
- CSV 保存原始事件；JSON 汇总测量结果及测试覆盖缺口。分析器不把收不到样本当作策略拦截，也不把缺失数据当零。

## 本地复跑

在 Linux x86-64 Docker 环境，从仓库根目录运行：

```sh
docker build -f deploy/Dockerfile --build-arg JOBS=2 -t vlg:local .
bash deploy/verify.sh evidence 5
```

Docker 构建执行 C++/Python 测试，脚本运行成对的故障、压力、慢端使用时效对照，以及实际 ROS 健康状态订阅。输出目录须是新目录。运行限定 2 CPU 配额和 4 GiB 内存，不发布公网端口；容器仅使用内部回环及 DDS 共享内存。查看 `evidence` 中的 `summary.json`、每轮 `report.json`、CSV 和日志。

不安装 ROS 2 或 vSomeIP，也能测试 C++ 核心、SDK 和本机遥测（UDP 测试另需 Python 3.8+）：

```sh
cmake -S . -B build-core -DVLG_FULL_STACK=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build build-core -j2
(cd build-core && ctest --output-on-failure)
```

## 可选：真正走 SOME/IP 网络路径

默认压测用本地路由。要验证标准 UDP SOME/IP-SD + TCP 接入，用同一镜像运行：

```sh
bash deploy/verify-network.sh evidence-wire
```

它会在同一主机创建两个隔离的 IPv6 容器，远端测试发送器通过服务发现和 TCP 把样本送到实际网关，再由实际 ROS 2 订阅者读取。不会开放公网端口，也不把这个试验计入本地路径的吞吐和时延报告。

## 可选：机器人与工业标量遥测

Linux 上可单独构建 `vlg_telemetry`，通过本机 UDP 接收多路带采样时间的标量，按流判断停更并输出 JSONL。仓库提供里程计速度、设备温度两路模拟验收；不需要 ROS 2 或 vSomeIP。见[运行方式、报文和适用边界](docs/telemetry.md)。

## 设计、边界与来源

- [链路和验收定义](docs/architecture.md) · [样本时效策略](docs/freshness.md) · [云端实测结果](docs/results.md) · [复跑和核验](docs/benchmark.md) · [春招面试口径](docs/interview.md)
- 参考 [埼玉大学 Azumi Lab 的 ROS 2 / AUTOSAR AP 网桥](https://github.com/azu-lab/ROS2_AUTOSARAP_Bridge_Converter/tree/40231ce)，直接在构建中读取其 GNSS 部署定义。随附代码及许可证见 `transport/third_party/azu-lab`；其余 vSomeIP 依赖固定到 COVESA 3.5.11 的提交。我们没有复用其占位字符串作定位数据，也不宣称与其 CommonAPI 应用载荷互通。
- 这是**模拟 GNSS、单机多进程**的验证台。当前 vSomeIP 路由是回环 TCP，DDS 压测用 Fast DDS 共享内存；不代表跨机器 SOME/IP SD、车规合规或完整 AUTOSAR AP。
