# 命令行（`hpcjobs`）

[← 返回 README](../../README.zh-CN.md) · [English](../cli.md)

在终端里看正在跑的 dashboard（只用标准库，Python ≥ 3.8）。用 `install.py` 装（在 `~/.local/bin` 放一个小启动脚本；Windows 上是 WindowsApps 里的 `hpcjobs.cmd`），或者在这个目录 `pip install .`（只装
`hpcjobs.py`；dashboard 本身还是在这个目录跑，`install.py` 会把目录记在 `~/.config/hpcjobs/home`）。

```bash
hpcjobs                         # = hpcjobs show：精简总览，按终端宽度排版
hpcjobs show -F                 # 全部：收起来的分区、所有 job 组、刚结束的
hpcjobs show mycluster gpu      # 只看一个集群，还可以再指定 QoS 或分区
hpcjobs status                  # 服务在不在跑、各集群连得上吗、上次刷新
hpcjobs recommend               # 哪里有空闲而且额度没用满、被挂起的 job 和 release 命令、模型推荐交到哪
                                # （--cpus 128 --time 48 --gpus 1 -c mycluster）
hpcjobs refresh [集群]          # 刷新全部或一个集群，刷完显示
hpcjobs configure | restart | uninstall | web
```

数据来自 dashboard 的 `/api/jobs`（地址按 `config.yaml`；`--url` 或 `HPCJOBS_URL` 可以改）。接管道或设了 `NO_COLOR` 时不带颜色；`HPCJOBS_LANG=en|zh` 选语言。
