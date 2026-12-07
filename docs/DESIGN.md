# Design notes

How the dashboard is built and the rules it keeps. Read this before changing behaviour or sending a pull request;
the user guide is the [README](../README.md) and the other files in this folder, plugin authoring is
[plugins/README.md](../plugins/README.md).

## What it is (and is not)

A **user-side, read-only** dashboard for one person's HPC jobs across several clusters (Slurm, and SGE), reached
only through that person's own `ssh`. Nothing is installed on the clusters, no admin rights, no daemon, no API
token: the only access it has is what the user's ssh key already gives.

Not goals: managing other users' jobs, submitting or cancelling jobs, replacing the scheduler's own tools, or being
a site-wide monitoring system.

## Architecture

```
                 ┌──────────── one ssh per cluster per refresh ────────────┐
 clusters  ◀─────┤  commands batched, output split by @@SECTION markers    │
 (Slurm / SGE)   └─────────────────────────────▲───────────────────────────┘
                                               │  task queue (one task at a time; a refresh polls clusters in parallel)
                         schedulers/ (parse) ──┤
                         backlog / predictor   │
                         plugins (folder/jobs) │
                                               ▼
                          backend state + .dashboard_cache.json
               ┌───────────────┬───────────────┼────────────────┬──────────────┐
          8787 web page    8786 text API    8788 MCP        hpcjobs CLI
          (people, PWA)    (agents, TSV)    (agent tools)   (terminal)
```

| Part | Files |
|---|---|
| Web page | `app.py` (Flask, backend, task queue), `templates/index.html` (all UI, vanilla JS, no build step) |
| Agent text API | `textview.py` (routes, aligned text view), `agentview.py` (TSV endpoints + the guide at `/`) |
| MCP server | `mcpserver.py` (streamable HTTP, plain JSON) |
| CLI | `hpcjobs.py` (the only module `pip install .` installs; talks to a running dashboard) |
| Schedulers | `schedulers/base.py` (`Scheduler` base class + feature flags), `slurm.py`, `sge.py` |
| Models | `backlog.py` (queue backlog), `predictor.py` + `waitlog.py` (wait-time model and its data) |
| Job folders | `jobfiles.py` (reads a job's work folder over ssh) |
| Plugins | `pluginhost.py` (discovery, lazy loading, running), `pluginapi.py` (helpers for plugin authors), `plugins/` |
| Config | `configedit.py` (comment-preserving edits of `config.yaml`), `install.py` (interactive installer) |
| Storage | `storage.py` (SQLite via the standard library: waitlog + page cache; `storage: files` falls back to CSV / JSON) |
| ssh | `sshutil.py`, `ssh_askpass_abort.*` (kills ssh as soon as it asks for input) |
| Text | `i18n.py` (`L(zh, en)`) |

All four faces read the same backend state, so they always agree. Opening the page never waits for ssh: it shows
the cached data with its age.

## Principles

1. **Read-only, zero trust.** The dashboard never changes anything on a cluster. Actions (`scancel`,
   `scontrol release`, resubmit) are shown as commands to copy, for a person (or an agent, after the person
   confirms) to run.
2. **ssh only when asked.** Manual refresh, an auto-refresh interval the user chose, or reading a folder the user
   (or an agent on their behalf) opened. One ssh per cluster per refresh, all commands batched. No hidden
   retries or connection tricks: when to try again is the user's decision.
3. **Never handle secrets.** No passwords, passphrases or 2FA codes, not even typed into the page. When the server
   asks for input, the askpass helper kills ssh, nothing is sent, and the page says "2FA needed"; the user logs
   in once in a terminal and refreshes.
4. **Freshness is always visible.** Every agent answer starts with each cluster's data age or why it is stale; the
   page shows stale notes and ssh failure counts.
5. **Estimates are labelled as estimates.** Slurm's start estimate, `sbatch --test-only`, the wait-time model and
   the backlog model are rough. Say so wherever they appear; prefer the scheduler's own records when they exist.
6. **Optional means a toggle.** Anything optional is switchable in the UI and saved to `config.yaml` with
   `configedit.py`: only the affected lines change, comments are kept, and the result is checked with a YAML
   round trip before writing.
7. **Code-specific logic lives in plugins.** VASP, LAMMPS, CP2K, Abaqus ... each is a plugin
   (one sub-package with a literal `MANIFEST`), loaded only when switched on. The dashboard's own optional checks
   are plugins too. Plugins follow rules 1–3: read-only, no installs, missing cluster-side tools are reported with a
   hint.
8. **Few dependencies.** The server needs Flask and PyYAML (scikit-learn optional). `install.py`, `configedit.py`,
   `sshutil.py`, `hpcjobs.py`, `pluginapi.py` and `storage.py` use the standard library only and must stay that way, so they run
   on a bare cluster login node or a fresh laptop.
9. **Only the user's own jobs.** Cluster-wide numbers (load, backlog, idle nodes) are aggregates for context;
   other users' jobs are never listed.
10. **Works on a phone.** Hover tooltips also work on tap; layouts collapse below 640 px; the page is an
    installable PWA.
11. **Bilingual.** Every UI string is in both `I18N.zh` and `I18N.en` in `index.html`; backend messages use
    `L(zh, en)`.

## Agent API conventions (8786)

Designed together with the agents that use it; keep it stable.

- Line 1: `# <endpoint> generated=<time> <cluster>=ok(age 12m)|STALE(age 41h: <why>) ... help=GET /help`
- Line 2: `#` + fixed column names.
- Then TSV rows: nothing truncated, `-` for empty, an optional `# summary:` line at the end.
- `?fmt=json` and `?fmt=text` give the same data in other shapes.
- New columns are appended at the end; the meaning of existing columns stays the same.
- Agent-triggered refreshes are rate-limited per cluster.
- `GET /` is a guide that lets an agent with no prior context get going (quick start with sample output).

## Visual semantics

Keep these consistent across cards, tables, pies and the Gantt view (they are theme tokens in `index.html`, with a
colour-blind-safe variant):

| Colour | Meaning |
|---|---|
| green | my running jobs; on a pie, one segment per job, thinner = less time left (log scale of the fraction left), each segment shrinking back to the fraction left and springing out again |
| yellow | pending / queued |
| purple | waiting on dependencies |
| blue | held (release to run) / other |
| red | won't start / node down; on a pie also nodes in maintenance or reservations and idle that Slurm has set aside for higher-priority queued jobs (all unusable) |
| gold | quota headroom; filling clockwise = idle capacity I can use now, slower when more jobs would be ahead of a new one |
| orange → red → purple | quota pressure when full (log scale of days to clear) |

Plugin health icons before a job's state: green ✓ ok, yellow ! warning, red ✗ error, grey ✓ finished normally.
Pies on cards give every slice at least 30° so small slices stay visible; the enlarged pie (hover / tap) is drawn
to true proportions. Prefer tooltips to legends; put long explanations behind a `?` button.

## Extending

- **A new code / check** → a plugin, see [plugins/README.md](../plugins/README.md). `code_status` and
  `fem_status` are one table of signatures each and the easiest to copy.
- **A new scheduler** (PBS, LSF ...) → a subclass of `schedulers/base.py:Scheduler` that declares the commands, the
  parsers and its `FEATURES`, registered in `schedulers/__init__.py`. The page only shows what a cluster's
  features support.
- **A new setting** → a default in code, an entry in `config.example.yaml`, a control in the UI saved through
  `configedit.py`, and both languages for its label.

## Contributing checklist

- Run the tests: `python -m unittest discover -s tests -t .` (no ssh; see `tests/fakecluster.py`). New behaviour gets a
  test: a plugin gets a sample folder in `tests/test_plugins.py`, a parser gets canned output in `tests/fakecluster.py`.
- Test on a copy, not on a dashboard you rely on: copy the repo, set other ports in its `config.yaml`
  (`port`, `text_port`, `mcp_port`), start it, check with `curl` and a browser (also at phone width), then stop it.
  Flask caches templates: restart after editing `index.html`.
- Read-only ssh to your clusters is fine for testing; never add a command that writes on a cluster.
- Every new UI string in both languages.
- Keep the stdlib-only modules stdlib-only.
- No personal paths, usernames or hostnames in committed files (`config.yaml` is not in git; use
  `config.example.yaml`).
- Predictions and estimates labelled as rough; data age visible.
