# Plugins

A plugin adds a check to the dashboard: what kind of calculation a job is, whether a VASP / LAMMPS / CP2K / Abaqus
run is healthy, whether a folder is too big, how to release a held Slurm job. The layout follows VS Code
extensions: **one Python sub-package per plugin**, with a `MANIFEST` dict (like `package.json`) and plain functions.
Plugins are found dynamically: built-in ones in this folder, your own in `~/.config/hpcjobs/plugins/` (or the
folders in `plugin_dirs` in `config.yaml`), and pip packages that declare an entry point in the group
`hpc_dashboard.plugins`. Restart the dashboard after adding or editing a plugin.

The **🧩 Plugins** button in the top bar opens the plugin center: search box, plugins grouped by category,
on / off switches (saved as `plugins_disabled`), and every setting as an input (saved under `plugin_options`).
8786 `GET /plugins` gives the same list for agents.

Plugins are loaded on demand: at start-up the dashboard only reads each plugin's `MANIFEST` with `ast` (no plugin code
runs), which is enough for the plugin center and search. A plugin's module, and whatever it imports, is loaded only
when the plugin is on (at start-up, or when you switch it on). So keep `MANIFEST` a plain literal with a `kind`;
otherwise the plugin has to be imported at start-up to read it.

Plugins never change anything on a cluster and never install anything. A plugin's shell command runs under your
cluster account, in the job's folder, so only install plugins you trust.

## Built-in plugins

| name | kind | what it does |
|---|---|---|
| `job_type` | folder, exports | Works out the code (VASP = INCAR + POSCAR + POTCAR, KPOINTS optional; LAMMPS, CP2K, QE, Gaussian, ORCA, CASTEP, FHI-aims, ABINIT, Q-Chem, GROMACS, NWChem, SIESTA ...) from file names, plus signatures grepped in files < 100 KB ("deep" mode). Also runs the cheap checks on running jobs after each refresh (status icons). |
| `vasp_status` | folder, auto | OSZICAR energies, converged?, custodian-style error catalogue, SCF stuck at NELM, rising / positive energy, hung job |
| `vasp_progress` | folder | pymatgen on the cluster: energies + max forces, oscillation, forces converged (slow, so only when a job is expanded) |
| `lammps_status` | folder, auto | progress (thermo step vs `run` lengths), temperature / energy sparklines, ERROR catalogue, dangerous builds, stale log |
| `code_status` | folder, auto | CP2K, QE, Gaussian, ORCA, CASTEP, FHI-aims, ABINIT, Q-Chem, GROMACS, NWChem, SIESTA: normal termination, errors, SCF not converged |
| `fem_status` | folder, auto | Abaqus, CalculiX, ANSYS MAPDL, LS-DYNA, Code_Aster, COMSOL, Elmer, OpenFOAM: adds its own detection rules, then termination / errors / non-convergence |
| `md_status` | folder, auto | AMBER (pmemd / sander), NAMD, DL_POLY, CHARMM |
| `chem_status` | folder, auto | Psi4, Molpro, Turbomole (incl. jobex `converged` / `not.converged`), OpenMolcas, GAMESS(US), xtb / CREST |
| `solid_status` | folder, auto | CRYSTAL, DFTB+, Wannier90, LOBSTER (incl. charge spilling >= 5%), GULP, GPAW |
| `cfd_status` | folder, auto | ANSYS Fluent, ANSYS CFX, SU2, FDS, Code_Saturne, Nek5000, MOOSE |
| `climate_status` | folder, auto | WRF, MITgcm, CESM (last line of `CaseStatus`), MPAS, NEMO |
| `dir_size` | jobs | big folders / too many files (thresholds editable) |
| `same_dir` | jobs | several active jobs writing in the same folder |
| `near_timeout` | jobs | running jobs close to their time limit with no follow-up job |
| `slurm_release` | jobs | the `scontrol release` command for held jobs |
| `carbon` | jobs, report | energy and CO2e of past jobs (Green Algorithms method), per cluster / month / biggest jobs |

## Status icons

Folder plugins may return a `status`: `ok` (running, nothing wrong), `warn`, `error`, `done` (finished normally /
converged). The dashboard keeps the worst per folder and shows it before the job state: green ✓, yellow !, red ✗,
grey ✓ for done, with the notes in the tooltip, plus the detected type. On 8786 `/jobs` they are the `type` and
`health` columns.

They come from two places: expanding a job (all enabled folder plugins), and the **automatic check after each
refresh** (one extra ssh per cluster, only the running jobs' folders, at most `auto_max_dirs`, only plugins with
`auto: True`, no `du` / file tails). Turn it off with the `auto_check_running` setting of `job_type`.

## Writing a plugin

```
~/.config/hpcjobs/plugins/my_check/
    __init__.py        # MANIFEST + functions
    remote.py          # optional: a script that runs on the cluster (python or sh)
```

```python
from pluginapi import finding, grep_catalog     # helpers, stdlib only

MANIFEST = {
    "name": "my_check",                 # unique; folder name by convention
    "displayName": "My check",
    "version": "0.1.0",
    "description": "One or two sentences; the plugin center search looks at this, name, category and tags.",
    "category": "vasp",                 # general / vasp / lammps / codes / fem / slurm / anything (shown as a group)
    "tags": ["vasp", "dos"],
    "kind": "folder",                   # "folder": runs in a job's folder; "jobs": runs locally on every refresh
    "depends": ["job_type"],            # other plugins that must be on (greyed out with the reason otherwise)
    "appliesTo": ["vasp"],              # only for folders job_type detected as these types
    "auto": False,                      # True = cheap enough for the automatic post-refresh check
    "requires": {"local": [], "remote": {"python": ["pymatgen"], "commands": ["grep"]}},
    "installHint": {"remote": "pip install --user pymatgen"},
    "remote": {"script": "remote.py", "interpreter": "python", "timeout": 60},   # or define remote(options)
    "settings": {"window": {"type": "number", "default": 10, "description": "shown in the plugin center"}},
    # "detect": [{"type": "mycode", "files_all": ["in.mycode"]}],   # extra job_type rules (see job_type's CATALOG)
}


def remote(options):
    """Shell run in the job's folder on the cluster (instead of MANIFEST["remote"]["script"]).
    $HPC_JOB_TYPE holds the detected types. Keep it fast and read-only; output is capped (plugin_output_kb)."""
    return f"tail -n {int(options['window'])} OSZICAR"


def analyze(ctx):
    """Runs locally. ctx: output, options, types, cluster, dir, jobs (the jobs in this folder), running,
    files, ls, count, size_kb."""
    lines = ctx["output"].splitlines()
    findings = grep_catalog(lines, [(r"ZBRENT", "error", "ZBRENT failed", "restart from CONTCAR")])
    return {"summary": {"lines": len(lines)},           # number lists are drawn as sparklines
            "findings": findings,                       # finding(level, message, action): info / warn / error
            "status": "error" if findings else "ok" if ctx["running"] else None}
```

A `remote.script` file gets its settings as JSON in the environment variable `HPC_PLUGIN_OPTIONS`; with
`interpreter: python` it runs with the cluster's `plugin_python` (per cluster or top level in `config.yaml`).
Missing cluster-side requirements are reported with the install hint instead of running the plugin.

`kind: "jobs"` plugins work on the job list instead of a folder:
- `alerts(ctx)` returns alert dicts for the page (see `dir_size` / `near_timeout` for the format);
- `patch_alerts(alerts, ctx)` edits the alerts made by others (see `slurm_release`);
- `analyze_jobs(ctx)` returns findings per cluster.
- `report(ctx)` (with `"report": {"title": ..., "title_zh": ...}` in `MANIFEST`) returns a report computed on demand,
  shown under **Plugin reports** on the page and as 8786 `GET /report?plugin=<name>`:
  `{"period": ..., "cards": [{"label", "value", "tip"}], "tables": [{"title", "columns", "rows"}], "notes": [...]}`;
  any text can be `L(zh, en)` from `pluginapi`. Its `ctx` has `history` (rows of `waitlog/jobs.csv`), `jobs` (cached jobs,
  recently ended ones with `cpu_eff` / `max_rss_mb` / `mem_req_mb`), `days`, `now`, `options`, `config`, `clusters`.
  See `carbon`.

`ctx` has `jobs`, `inspect` (folders read so far), `options`, `config`, `scheduler_for(cluster)`, `dir_key`.

Look at the built-in plugins for complete examples. For another code the easiest is a signature table with
`pluginapi.sig_remote` / `sig_analyze` (see `md_status`): per type the output files to tail, a done regex, error and warning
regexes with a message and a suggested fix, and optional marker files (`done_files` / `error_files` / `warn_files`).
The regexes run in GNU `grep -E` on the cluster and in Python: use `\s`, `\w`, `[0-9]`, not `\d`. The strings in the
built-in tables were checked against each code's source, public output files or manual (sources in each docstring).
