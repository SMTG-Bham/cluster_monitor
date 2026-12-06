# 安装和运行

[← 返回 README](../../README.zh-CN.md) · [English](../install.md)

## 开始之前

- 跑 dashboard 的电脑上有 Python 3.8 以上。服务端需要 Flask 和 PyYAML（`install.py` 会装）；scikit-learn 可选，排队时间模型才用。
- `ssh <集群>` 不用输密码就能登录：ssh key + agent，或者 key 没设密码。`~/.ssh/config` 里的 Host 别名、ProxyJump、跳板机照常使用。
- 需要 2FA 的集群：2FA 登录还在有效期内就能用；dashboard 不会替你输验证码（见[原理](how-it-works.md#ssh-和-2fa)）。

## install.py

```bash
cd cluster_monitor
python3 install.py
```

`install.py` 是交互式的（只用标准库，任何 python3 都能跑）：
1. 选用哪个 Python 运行 dashboard，检查 / 安装 flask + pyyaml
2. 可以读取 `~/.ssh/config`，可以挨个 ssh 上去测试哪些 Host 有 Slurm（只跑
   `command -v sbatch`；要 2FA/密码的直接跳过，不会替你输入），然后选要监控的集群
3. 问监听地址、端口、自动刷新、历史时长、目录大小报警、要不要收集等待时间数据，以 `config.example.yaml` 为模板生成 `config.yaml`（保留注释；已有的会先备份）
4. 可以顺便装成服务，自动启动（见下）
5. 可以顺便装命令行工具 `hpcjobs`（见[命令行](cli.md)）

已经有 `config.yaml` 时再运行 `install.py` 就是**配置模式**：列出现有集群，可以从 `~/.ssh/config`
加（可以顺便测试有没有 Slurm / SGE）、手动加 ssh 别名、启用 / 停用、删除集群，或者全部重新生成。只改 `config.yaml` 里相关的几行（保留注释，先备份）；服务已经装好的话会问要不要重启。
`hpcjobs configure` 也是这个。

`config.yaml` 是你自己的文件，不进 git（仓库里只有 `config.example.yaml`），所以以后拉更新不会和你的配置冲突。也可以手动把 `config.example.yaml` 复制成 `config.yaml` 再改。手动运行 `python app.py`，然后浏览器打开 `http://127.0.0.1:8787`（端口见 config.yaml）。

## 装成服务（自动启动）

`python3 install.py` 最后一步会问要不要装；改了代码或 config.yaml 之后用
`python3 install.py --restart` 重启，`python3 install.py --uninstall` 删除。装之前先把手动跑的
`python app.py` 停掉，不然端口会冲突。不同系统装的东西不一样：

| | 装的是什么 | 什么时候启动 | 挂了自动重启 | 日志 |
|---|---|---|---|---|
| Linux | systemd 服务 `hpc-dashboard`（要 `sudo`） | 开机 | 是 | `journalctl -u hpc-dashboard -f` |
| macOS | launchd 的 `~/Library/LaunchAgents/local.hpc-dashboard.plist`（不用 sudo） | 登录后 | 是 | `dashboard.log` |
| Windows | 启动文件夹里的 `hpc-dashboard.cmd`，用 `pythonw` 后台跑（不用管理员） | 登录后 | 否 | `dashboard.log` |

都以你自己的用户身份运行，用你的 `~/.ssh/config` 和 key。Linux 的系统服务拿不到桌面的
ssh-agent，所以 key 不能设密码；macOS 的 LaunchAgent 在你的登录会话里跑，能用 ssh-agent /
钥匙串。Linux 上也可以直接 `sudo systemctl restart hpc-dashboard`。

## Windows 和 2FA

用 Windows 自带的 OpenSSH（`OpenSSH_for_Windows`）时，掐断 ssh 的小脚本是
`ssh_askpass_abort.cmd` + `ssh_askpass_abort.py`：找到弹提示的那个 `ssh.exe`，在它发出任何东西之前把它结束，所以 2FA 集群和 Linux 上一样，2FA 有效期内能直接用。Windows 的 OpenSSH 在 askpass 失败时会发**空回答**，所以 dashboard 先自检一次：PATH 上的 ssh 不是 Win32-OpenSSH（比如 Git for Windows 的）或者小脚本跑不起来，就退回只用 key / ssh-agent 登录（`BatchMode=yes`，2FA 集群显示"需要 2FA"）；设 `CM_SSH_BATCHMODE=1` 可以强制这样。小脚本起来了但 python 没起来时，它什么都不回答，等 ssh 超时。另外 Windows
的 OpenSSH 没有 `ControlMaster`，`~/.ssh/config` 里的连接复用在那边不起作用。
