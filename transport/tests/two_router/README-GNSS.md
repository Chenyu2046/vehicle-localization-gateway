# 可选：双容器 SOME/IP-SD 到 ROS 2 的定位回放实验

这是 `transport/tests/two_router` 的可选扩展，不改变默认单机模式、发布版提供方的端点身份检查或原二进制互通用例。发送端仍是固定对端的测试夹具。网关、监听者、载荷编解码和时效处理采用 V5 正式版本。

- `gnss-first`：匹配远端接收通道后，50 Hz 生成 30 条同位置的新捕获（epoch 1，序号 0–29），持久化第 29 条的原始 VLG1 内容，再发送 25 条相同捕获的缓存通知。
- `gnss-second`：是新的发送进程（同一容器 IP），先验证并读取第 29 条，再生成 30 条 epoch 2 新捕获。序号 8、16 后各重播一条旧样本。年龄计算要求两个容器共享同一 Linux 单调时钟。
- `gnss-gateway`：先载入专用 IPv6 接收配置，再执行 `/opt/vlg/build/vlg_gateway`，不更换应用逻辑。监听者和网关驻留在同一容器、使用原 Fast DDS SHM 配置。
- 提供方输出原 `kind,at_ns,epoch,sequence,captured_ns,decision,scenario` CSV；stderr 分开采集。两次提供方均应打印 `subscriber=0 request_client=0x4501 reliable=1 echo=match`，否则未证明它通过专用远端握手。
- 证据路径 `VLG_REPLAY_FILE` 默认为 `/evidence/replay.vlg`。每次实验、每个 A/B 模式用新目录，保留原始 CSV、stderr 和回放文件。默认运行结束前留 100 ms 传输排空，不作为测量条目。

## 准备

以 V5 仓库为构建上下文，在已安装 ROS 2 和 vSomeIP 的环境中：

```bash
dir=transport/tests/two_router
prefix=/opt/vsomeip
c++ -std=c++17 -pthread \
  -I build/transport -I include -I src -I "$prefix/include" \
  "$dir/fixture.cpp" -L "$prefix/lib" -lvsomeip3 -o fixture
python3 "$dir/run_wire.py" --profile gateway > gateway.in
python3 "$dir/run_wire.py" --profile provider > provider.in
```

镜像根放置 `/fixture`、`/gateway.in`、`/provider.in`。为每个容器提供可写的 `/tmp`，仅挂载本次的 `/evidence`，不对宿主机发布端口。正常启动和停机由试验脚本负责。

离线校验用同一工作负载，不需要权限、Docker 或 ROS 2：

```bash
c++ -std=c++17 -pthread -I include -I src \
  "$dir/workload_probe.cpp" -o build/vlg_wire_workload_probe
tmp="$(mktemp -d)"
build/vlg_wire_workload_probe "$tmp/replay.vlg"
```

应打印 87 条有效 VLG1 载荷，同时验证保留原捕获、重复冻结、重启后序列和缺失回放文件保护。这个检查不是网络传输证据。需等待两容器内实际跑完并校验收发、A/B 和 DDS 消费，才可声称完整实验通过。
