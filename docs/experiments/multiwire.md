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

### 发现与复验

最初[实际运行失败](https://github.com/Chenyu2046/vehicle-localization-gateway/actions/runs/51419652954)：主源尚未通过就绪回执，故不能计为任何恢复。保留[开启诊断的失败运行](https://github.com/Chenyu2046/vehicle-localization-gateway/actions/runs/51421184933)后，看到 TCP 已连接，但服务发现拒绝事件组订阅。此前通用 JSON 写出函数按字母排序。固定版本 vSomeIP 在处理 service 的各成员时即解析事件组；如果 eventgroups 先于 events，缺失的事件会得到默认不可靠配置。修复只改变**输入给 vSomeIP 的配置**的序列化顺序，要求先定义事件、再引用事件组，没有放宽对端身份、端点或可靠 echo 校验。参考[固定依赖的解析实现](https://github.com/COVESA/vsomeip/blob/f58ba578c8c04e02dcf08d3ebcb9a71ca1e203ea/implementation/configuration/src/configuration_impl.cpp#L1900-L1950)。

[修复后原拓扑实跑](https://github.com/Chenyu2046/vehicle-localization-gateway/actions/runs/51422482918)和下载后的 Python 独立复算均通过。三个发送器在强杀前重叠 982.19 ms；最后主源采集到检测 200.24 ms；主机开始发 kill 命令到获取首条备源位置 218.45 ms（其中 Docker kill 指令至确认退出用 103.90 ms，**不要把两个计时相加**）。遥测读端在故障前、首次备源采纳后的各 500 ms 均采纳了 21 条。旧两容器也复验通过：每臂到达网关 87/87，开启门控后快端采纳 60/60 新样本、0/27 回放。

[机器可读结果](results/four-namespace.json) · [原始 96,074 字节 ZIP](https://github.com/Chenyu2046/vehicle-localization-gateway/actions/runs/51422482918/artifacts/17700841821)，SHA-256：`e1bb63d52f263a52e786710bc8535ec83b1fbd418db1bf672ceee62c3c53c2e3`。这些是一次同机注入观察，不是车级 SLA。
