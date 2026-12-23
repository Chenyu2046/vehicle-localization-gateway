# 多服务独立网络空间联调

要验证的是：不同源的服务发现可以同时工作，定位主源退出时另一条遥测路由不被中断。不是四台实体 ECU 或跨物理时钟实验。

| 容器 | 服务与实例（十进制） | 观测对象 |
|---|---|---|
| primary | 100 / 50 | 定位主源 epoch 8 |
| backup | 100 / 51 | 定位备源 epoch 1 |
| telemetry | 101 / 50 | 遥测源 |
| gateway | 不配置远端服务地址 | 生产网关与两个独立 DDS 读进程 |

使用启用 IPv6 的 Linux Docker，创建内部专用网，不发布任何端口。每个发送器必须观测到真正的可靠 TCP 回执。两条输出故意使用带来源和网关身份的 VLG2 字符串；标准 ROS NavSatFix 的独立实收及 500 m 跳变实验见 [NavSatFix](../navsatfix.md)。

```sh
docker build -f deploy/Dockerfile --build-arg JOBS=2 -t vlg:local .
python3 tools/multiwire.py run multiwire-evidence
python3 tools/multiwire_report.py multiwire-evidence
```

最后一条只读磁盘，不使用 Docker。检查的是四个不同网络空间、三源在故障前至少同时发送 250 ms，主源容器实际被 SIGKILL 以及独立读端的首次备源采纳；并对另一条路由检查故障前和恢复后各 500 ms 的采纳记录。发送意图、发送确认、网关发布、实际采纳分别记录。故障时刻以主机发出 kill 命令前至确认退出后的区间表示；从发起 kill 到首次采纳备源不是精确硬件掉电延迟。任何一个发送程序未就绪、没有唯一切源、无独立采纳或审计不守恒都算不通过，原始数据保留用于定位。