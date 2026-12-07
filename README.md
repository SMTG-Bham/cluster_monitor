<p align="center"><img src="static/icon-512.png" width="120" alt="急 logo: a ring of job states around the character 急 (impatient)"></p>

<h1 align="center">HPC Job Dashboard</h1>

<p align="center"><b>For the impatient, by the impatient.</b><br>
All your jobs on all your clusters, on one page, over your own ssh.</p>

<p align="center">English · <a href="README.zh-CN.md">中文</a></p>

A small web page you run on your own computer. It logs in to your clusters with the ssh keys you already have and
shows what is running, what is waiting and why, which jobs will never start, and roughly when the rest will start.
Slurm and SGE, any number of clusters. Nothing is installed on the clusters, no admin rights are needed, and it only
reads: it never changes anything there.

## Install

```bash
git clone https://github.com/lamdalamda/cluster_monitor.git
cd cluster_monitor
python3 install.py        # answer a few questions; Enter takes the default
```

You need Python 3.8 or newer, and `ssh <cluster>` must log in without typing a password (an ssh key, plus an entry
in `~/.ssh/config` if you use aliases or jump hosts). `install.py` installs Flask and PyYAML, finds your clusters in
`~/.ssh/config`, writes `config.yaml`, and can set it up to start automatically. On Windows use `python` instead of
`python3`. Details: [docs/install.md](docs/install.md).

## See your status

Open <http://127.0.0.1:8787> and click **Refresh** (if you didn't let `install.py` start it, run `python3 app.py`
first).

<p align="center"><img src="docs/img/pies.png" alt="Two cluster cards with one ring per partition"></p>
<p align="center"><sub>Demo data. One ring per partition: green = your running jobs, gold = idle and within your
limits (you could use it now; it fills faster when fewer jobs are ahead of you), blue = other users, red = down or drained.</sub></p>

You get:

- **one card per cluster**: your running and queued jobs per QoS and partition, how busy each partition is, and a
  rough expected wait;
- **the job table**: jobs grouped by name (so a dependency chain is one row), why each queued job is waiting, and
  what finished since the last refresh;
- **alerts**: jobs that will never start, held jobs (with the command to release them), several jobs running in the
  same folder;
- a page that works on a phone too, and a terminal view: `hpcjobs` ([docs/cli.md](docs/cli.md)).

Times it predicts are rough estimates, not promises. For a model of your queue waits, `pip install scikit-learn` and
click **Train / update model** on the page ([docs/wait-prediction.md](docs/wait-prediction.md)).

## More

| | |
|---|---|
| [Install and run](docs/install.md) | `install.py`, configuration mode, running as a service, Windows and 2FA |
| [Using the page](docs/page.md) | every card, column, filter and alert |
| [Configuration](docs/configuration.md) | common `config.yaml` tweaks |
| [How it works](docs/how-it-works.md) | one ssh per cluster, 2FA, Slurm vs SGE, known limitations |
| [Wait-time data and prediction](docs/wait-prediction.md) | what is recorded, queue history, the wait model |
| [Plugins](docs/plugins.md) | checks for VASP, LAMMPS, CP2K, Gaussian, OpenFOAM … and a carbon footprint report |
| [For AI agents](docs/agents.md) | plain-text API (port 8786) and MCP server (port 8788) |
| [Command line](docs/cli.md) | `hpcjobs` |
| [Development](docs/development.md) | tests, design principles ([DESIGN.md](docs/DESIGN.md)), writing plugins |

## License

MIT, see [LICENSE](LICENSE).
