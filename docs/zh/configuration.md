# 配置

[← 返回 README](../../README.zh-CN.md) · [English](../configuration.md)

设置都在 `config.yaml` 里（你自己的文件，不进 git）；`config.example.yaml` 列出了所有选项和注释。再运行一次 `python3 install.py` 就是集群的配置模式（见[安装](install.md)）。有几样可以直接在页面上改，改完写回
`config.yaml`，只动相关的几行：隐藏集群或 QoS（顶上筛选里的眼睛）、插件开关和设置（🧩 插件）、自动刷新。

## 常见调整

- **只想看某几个集群**：在 `config.yaml` 里把不需要的集群 `enabled: false` 或删掉。
- **自动刷新**："立即刷新"旁边的下拉框（关 / 6 / 12 / 24 小时，从上一次刷新算起，手动的也算；存在 `.dashboard_settings.json`，比 config.yaml 里的 `auto_refresh_minutes` 优先）。刷新越频繁，排队模型的数据越好。
- **隐藏分区**：现在没有 job 的分区自动收进"其他分区"；每个集群还可以在 `hide_partitions`
  里写要隐藏的（支持通配符）。
- **"不会开始"告警**：排队原因匹配 `never_run_reasons` 的 job（DependencyNeverSatisfied、
  PartitionTimeLimit、QOSMax*PerJob*、被 hold、SGE 的 Eqw……见 config.example.yaml）在页面顶上告警，也不给它预测开始时间。自己能放出来的（BadConstraints，常常是节点临时下线留下的；自己 hold 的；
  SGE 的 hqw）告警里会附一条命令，点一下复制，比如 `scontrol release 1234,1235`
  （config.yaml 里 `release_command` 可以换）。
- **等依赖的 job**："我的"数字里不算排队，放在括号里，按依赖链最前面那个 job 分两边：它在跑就放运行数后面（跑完就轮到），它还在排队就放排队数后面，比如 `4 (+8) / 417 (+384)`。
- **想多看几个文件**：在 `inspect_files` 里加模式，比如 `OSZICAR`、`slurm-{id}.out`。
- **依赖链历史看不全**：加大 `history_hours`（sacct 查询范围），但太大会让每次刷新变慢。
- **并行刷新**：各集群同时刷新，最多同时 `refresh_parallel` 个（`1` = 一个接一个）。
- **想在手机/同事电脑上也能看**：把 `config.yaml` 里 `host` 改成 `0.0.0.0`，然后用你工作电脑的局域网 IP 访问。注意这样局域网内的人都能看到你的作业名字、路径和输出文件。用 `allow_from` 限制谁能打开（IP 或网段，其他地址返回 403），比如
  `allow_from: [127.0.0.1, "::1", 192.168.192.0/24]`，或者用防火墙。页面可以在手机上装成应用（Chrome 只允许 https 或 localhost 的页面这样装）。
- **SGE 的输出文件**：SGE 写的是 `job名.o12345`，给这个集群单独写 `inspect_files`，加上 `"*.o{id}"`。
- **关掉某些调度器功能**：单个集群写 `disable: [cluster_load, backlog]`（见[原理](how-it-works.md#调度系统slurm--sge)）。
