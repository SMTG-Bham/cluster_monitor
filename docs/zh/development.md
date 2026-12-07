# 开发

[← 返回 README](../../README.zh-CN.md) · [English](../development.md)

提 PR 之前请先看 [DESIGN.md](../DESIGN.md)（英文）：dashboard 是怎么搭的、必须遵守的原则（只读、不碰任何密码和验证码、只在被要求时 ssh、可选的东西都是开关、跟具体程序有关的都做成插件、依赖尽量少）。

- 要检查一个新程序 → 写插件：[plugins/README.md](../../plugins/README.md)。
- 要支持新的调度系统（PBS……）→ 写一个 `schedulers/base.py:Scheduler` 子类：见[原理](how-it-works.md#调度系统slurm--sge)。
- 每个界面文字都要同时写进 `templates/index.html` 的 `I18N.zh` 和 `I18N.en`；后端消息用 `L(zh, en)`。

## 测试

```bash
python -m unittest discover -s tests -t .
```

不 ssh，也不碰你的配置和数据：假的 Slurm 集群（`tests/fakecluster.py`）回答刷新命令，配置和数据放在临时目录（`HPCDASH_CONFIG` / `HPCDASH_DATA_DIR`）。测了：整个刷新流程（并行、解析、排位、最坏估计、waitlog、缓存、某个集群连不上），网页和 8786 接口（gzip / ETag、目录详情、TSV 约定、报告），每个内置插件在模拟的作业目录上用真的 shell 跑一遍，碳足迹公式，
SQLite 和文件两种存储，`configedit`，"只用标准库"的规定，（有 `node` 时）页面的 JavaScript 语法和每个界面文字中英文都有，以及（有 Chrome 和 `websocket-client` 时）在真的无头浏览器里点：顶上的筛选、搜索框、手机布局。每个改动都加一个测试。

## 图标和截图

`python tools/make_icons.py` 重新生成 `static/` 里的"急"字图标（需要 Pillow 和一个楷体字体）。

`python tools/readme_shots.py` 用演示数据重新生成 `docs/img/` 里 README 的截图（需要 Chrome 和 websocket-client）。
