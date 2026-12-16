# 怎么复跑、核对和解释压测

这组实验回答三个问题：网关能否认出重复采样；数据到达后，业务真正使用时是否已过期；慢端是应保留历史，还是尽快拿到最新位置？实测结果和版本见 [结果记录](results.md)。

## 复跑

在 Linux x86-64 上从仓库根目录执行，输出目录必须不存在：

```sh
docker build -f deploy/Dockerfile --build-arg JOBS=2 -t vlg:local .
bash deploy/verify.sh evidence 5
```

构建需要联网取依赖；运行时不开放公网端口。启动脚本为容器设置 2 CPU 配额、4 GiB 内存上限，并先检查 cgroup 读数。构建并行度、CPU 亲和性和 cgroup 配额是三件不同的事，不能据此推定其他环境也有相同限制。

第二个参数是每种对照的**配对次数**。每对包含两次独立运行，顺序轮换为 AB、BA。一次只用于验收。比较性能时至少跑五对，同时报告中位数、范围、有效样本数和丢弃。任一轮失败，批次不再输出成功汇总；留存现场，修正原因后使用新目录重跑。

| 输出子目录 | A / B 的唯一实验变量 | 共同条件 |
| --- | --- | --- |
| `smoke` | 网关透传 / 网关校验 | 50 Hz，200 ms 时限，源进程正常退出后重启 |
| `kill` | 网关透传 / 网关校验 | 与 smoke 同轨迹，但先受控强制退出源进程 |
| `pressure` | 网关透传 / 网关校验 | 目标 1,000 条/秒，共 3,000 条；慢端处理 25 ms |
| `consumer` | 使用点校验关闭 / 开启 | 网关校验开启，50 Hz 共 80 条，慢端处理 225 ms |
| `slow-depth` | 慢订阅端 KeepLast 16 / 1 | 两级校验均开启，快端和发布端深度为 16，目标 1,000 条/秒，共 3,000 条；慢端处理 25 ms |

`health` 是独立的真实 ROS 订阅检查，不是上述配对实验。检查 `health/health.log` 是否按顺序出现等待、第一代有效、第一代陈旧、第二代有效。

晚加入检查可单独运行：`python3 tools/health_late_join.py --out evidence/late-health`。不启动模拟源。先由见证订阅者收到 `waiting`，再建立 volatile 订阅并确认网关已匹配两名读者，最后才创建 transient-local 订阅。要求后者读到保留的 `waiting`，volatile 读者在观测期内没有历史回放，同时网关数据 CSV 只有表头。这里检验的是状态保留，不是定位样本可用性。`valid` 状态中附带的是引起该次状态切换的样本，不是持续刷新的最新定位；业务使用仍应检查 `/vlg/fix` 的采样时间。

若已在本机编译全栈并加载 ROS 环境，可单独跑队列深度对照：

```sh
python3 tools/benchmark.py --scenario pressure --axis slow-depth \
  --rate 1000 --count 3000 --slow-ms 25 --repeats 5 --out evidence-depth
```

同一套本地 vSomeIP 端口不要并行使用。网关确认两个 DDS 订阅者匹配，运行器再核对两个订阅者上报的实际深度，然后才启动数据源。运行器只对自己创建的进程发信号。强制退出必须先见到就绪标记和 55 条已写入的发送记录，再确认第一代进程确实因 SIGKILL 退出。无此记录，不能算作崩溃恢复成功。

## 不启动 ROS，直接核对原始证据

只需要 Python 3.10+ 标准库。每次给审计工具一个包含 `summary.json` 的批次目录：

```sh
python3 tools/audit_batch.py evidence/slow-depth
python3 tools/audit_batch.py evidence/kill
```

工具从每个 `pair-N` 下的进程 CSV 和清单重算报告，核对执行顺序、逻辑输入、程序和配置摘要、每轮 `report.json` 以及批次统计。输出 `totals` 是各轮计数之和，不能用中位数乘以轮数代替。压力实验还给出 `use_windows`。任何核对失败都会以非零状态退出。

- `trace_sha256` 比较场景、真值标签、代次、序号、发送次序和采样时间的复用关系；独立进程的绝对时间戳本来就不同。该摘要不是坐标、字节流或实时调度时序的逐比特证明。
- `evidence_sha256` 覆盖参与复算的 CSV、清单、配对报告、汇总及新版的两端深度日志。它用于标识这份证据，不是数字签名。
- 单对复核例子：`python3 tools/report.py evidence/kill/pair-1/gate --baseline evidence/kill/pair-1/passthrough --check smoke --restart kill --deadline-ms 200`。

## 读数时先看分母

1. **入口和放行分开。** 冻结实验每臂发送 30 条坐标相同的真新样本、25 条原样重发、30 条新代次样本及 2 条迟到的旧代次帧。要求网关实收 87 条。27 条回放按身份识别，其中有些尚未达到 200 ms；只有 `stale_past_deadline` 统计时限已过的回放。告警后还要观测到冻结重发，才能证明告警发生在流量仍持续时。
2. **逐段对账。** `input_gap` 是发送与网关接收记录之差。网关已接纳的每条样本都应有发布、单槽替换或排队过期三种结果之一。再分别对比发布数和两个 DDS 读端的实收数。差额不能一概称作网络丢包，也不能算成策略拦截。
3. **到达不等于使用。** `fast` / `slow` 是订阅回调解码后记录；`fast_use` / `slow_use` 是处理后作决定的时刻。两者按同一读端的顺序与样本身份配对。只看 `accepted_age_us` 会漏掉被拒绝的高龄样本，因此也要看 `n`、`accepted`、`expired` 和 `accepted_past_deadline`。各臂实际分母可能不同。
4. **区分在发窗口和尾部排空。** 按每臂最后一条发送记录的单调时间切分：使用决定不晚于该时刻计入 `during_send`，其后计入 `after_last_send`。后者包含正在处理的一条以及积压。两臂采用相同排空预算。全窗口尾延迟可能由停发后的排空主导，不应拿它冒充持续发送期间的表现。
5. **时间点与单位。** 同一内核下的单调时钟记录纳秒，年龄为事件时刻减采样时刻，不是纯网络时延。单轮分位数用最近秩，批次列各轮分位数的中位数与范围；无样本时为 `null`。阶段速率为 `(记录数−1)/(末条时间−首条时间)`，不是额定输入或最大容量。
6. **恢复起点分开。** `signal_to_fast_ms` 从强制退出请求到快端首条新代次回调，含测试脚本约 350 ms 停机间隔；`process_spawn_to_fast_ms` 从启动新进程之前算起；`first_send_to_fast_ms` 从新代次首次发送算起。三者不能互换。
7. **资源开销。** `manifest.lifetime` 来自 Linux 子进程退出统计。CPU 以单核为 100%，包含启动、等待与收尾；RSS 为该进程峰值。若容器允许读取自身进程的 `/proc`，另有定期采样，不可将缺失的采样解释为零消耗。

在完整的一次 Docker 验收被保存后，运行 `python3 tools/audit_suite.py evidence`，可从原始行重算五个实验、核对 DDS 新读者与健康状态的观测顺序，并核对实际 cgroup 上限与二进制摘要，不会再启动网关。不要把不同构建或不同主机上的结果拼成一份完整验收。

需要验证标准 SOME/IP 网络接入时，可单独运行 `bash deploy/verify-network.sh evidence-wire`。它创建隔离的 IPv6 内部 bridge，用带回执的 UDP SD/TCP 实际跑过生产网关和快端，不对公网发布端口。默认压测仍用本地路由；双容器的 87 条对照不用于压力分位数。
