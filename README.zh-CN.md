<p align="center"><img src="static/icon-512.png" width="120" alt="急 logo：一圈作业状态色环，中间一个急字"></p>

<h1 align="center">HPC Job Dashboard</h1>

<p align="center"><b>你看，你又急。</b><br>
所有集群上的所有 job，一个网页看完，用的就是你自己的 ssh。</p>

<p align="center"><a href="README.md">English</a> · 中文</p>

在你自己的电脑上跑的一个小网页。它用你现有的 ssh key 登录各个集群，告诉你哪些 job 在跑、哪些在排、为什么在排、哪些永远不会开始，以及剩下的大概什么时候开始。支持 Slurm 和 SGE，集群数量不限。集群上什么都不用装，不需要管理员权限，而且只读：不会改动集群上的任何东西。

## 安装

```bash
git clone https://github.com/lamdalamda/cluster_monitor.git
cd cluster_monitor
python3 install.py        # 回答几个问题，一路回车也行
```

需要 Python 3.8 以上，并且 `ssh <集群>` 不用输密码就能登录（ssh key；用别名或跳板机的话在 `~/.ssh/config` 里配好）。
`install.py` 会装 Flask 和 PyYAML、从 `~/.ssh/config` 里找集群、生成 `config.yaml`，还可以设成开机 / 登录后自动启动。
Windows 上用 `python` 代替 `python3`。详细说明：[docs/zh/install.md](docs/zh/install.md)。

## 看状态

打开 <http://127.0.0.1:8787>，点**立即刷新**（没让 `install.py` 自动启动的话，先运行 `python3 app.py`）。

<p align="center"><img src="docs/img/pies.zh-CN.png" alt="两个集群卡片，每个分区一个圆环"></p>
<p align="center"><sub>演示数据。每个分区一个圆环：绿 = 你在跑的 job，金 = 空闲而且没超你的额度（现在交就能用上；前面排的 job 越少填得越快），蓝 = 别人在用，红 = 宕机 / 维护。</sub></p>

你会看到：

- **每个集群一张卡片**：每个 QoS 和分区上你在跑、在排的 job，每个分区有多忙，大概要等多久；
- **job 表**：按名字分组（一条依赖链就是一行），每个排队的 job 为什么在等，上次刷新以来结束了哪些；
- **提醒**：永远不会开始的 job、被挂起的 job（附上放出来的命令）、几个 job 同时在同一个目录里跑；
- 手机上也能看；终端里也能看：`hpcjobs`（[docs/zh/cli.md](docs/zh/cli.md)）。

页面上预测的时间都只是粗估，不能当承诺。想要排队时间模型：`pip install scikit-learn`，再在页面上点**训练 / 更新模型**
（[docs/zh/wait-prediction.md](docs/zh/wait-prediction.md)）。

## 更多

| | |
|---|---|
| [安装和运行](docs/zh/install.md) | `install.py`、配置模式、装成服务、Windows 和 2FA |
| [界面说明](docs/zh/page.md) | 每张卡片、每一列、筛选和提醒 |
| [配置](docs/zh/configuration.md) | 常用的 `config.yaml` 调整 |
| [原理](docs/zh/how-it-works.md) | 每个集群一次 ssh、2FA、Slurm 和 SGE 的区别、已知限制 |
| [等待时间数据和预测](docs/zh/wait-prediction.md) | 记录了什么、排队历史、等待时间模型 |
| [插件](docs/zh/plugins.md) | VASP、LAMMPS、CP2K、Gaussian、OpenFOAM 等程序的检查，以及碳足迹报告 |
| [给 AI agent 用](docs/zh/agents.md) | 纯文本接口（8786 端口）和 MCP 服务器（8788 端口） |
| [命令行](docs/zh/cli.md) | `hpcjobs` |
| [开发](docs/zh/development.md) | 测试、设计原则（[DESIGN.md](docs/DESIGN.md)，英文）、写插件 |

## 许可证

MIT，见 [LICENSE](LICENSE)。
