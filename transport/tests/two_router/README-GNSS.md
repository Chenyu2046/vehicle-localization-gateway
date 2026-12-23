# 双路由 GNSS 验收：真正的发布端、网关和 ROS 2 消费者

```sh
docker build -f deploy/Dockerfile -t vlg:local .
bash deploy/verify-network.sh wire-evidence
python3 tools/network_stack.py --check wire-evidence
```

实验在同一 Linux 主机的内部 IPv6 Docker 网络运行，不开放宿主端口，不连接真车。两个容器使用独立路由管理器，网关的配置不预填服务地址。接收方通过 SOME/IP-SD（UDP）发现服务，通过 TCP 收包；网关和 Fast DDS 消费者之间使用共享内存。共用单调时钟，因此这里不是跨物理主机的单向时延测量。

**当前验收不使用替身 provider。** `tools/wire_entry.py` 只给组播地址填入本容器的接口索引，然后用 `execve` 启动编译好的 `vlg_provider` 或 `vlg_gateway`。独立摘要同时核对两个发布进程记录的可执行文件 SHA-256 与镜像中同一二进制是否一致。原二进制互通用例的 `fixture.cpp` 仍只收发短二进制样例，不能用于 GNSS 实验。

- 第一个生产端生成 epoch 1 的 30 条真实新采样（模拟坐标不变），再回放同一原始数据 25 次。第二个进程生成 epoch 2 的 30 条，并夹入 2 条旧采样。
- 生产端必须为此次远程广播收到 `subscriber=0`，随后从配置期望的网关 client ID `0x4501`（十进制 17665）收到本次订阅探针的可靠回显。单独的订阅通知不能宣布 ready。这个标记确认本次数据路径就绪，不是应用层身份认证。
- 两个实验臂各记录 87 次真实网络输入。gate 应转发 60 条新采样、拒绝 27 条重复/旧采样；还要验证实际下游使用边界、所有子进程返回值、每个发布进程的独立回显和二进制哈希。
- 只有当前 SHA 的完整 `verify-network.sh` 成功，才能宣称该 SHA 的 UDP SD/TCP 验收通过。本地单进程或仅快照回放不等价。历史 V5 报告确曾使用测试发送夹具，不能作为此升级的生产端证据。
