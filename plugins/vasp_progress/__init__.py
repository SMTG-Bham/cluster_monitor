"""
VASP 进度（要集群上有 pymatgen）
================================
在集群上用 pymatgen 读 OSZICAR / vasprun.xml / INCAR（remote.py），在本机判断：
最近几步的能量和最大受力（网页上画成小折线）、能量上升 / 来回震荡、电子步顶到 NELM、受力是否达标。
pymatgen 光加载就要几秒，所以不放进刷新后的自动检查（auto = False），只在展开 job 时跑。
"""

import json

from pluginapi import finding

MANIFEST = {
    "name": "vasp_progress",
    "displayName": "VASP progress (pymatgen)",
    "version": "1.1.0",
    "description": "Energies of the last ionic steps and max forces (vasprun.xml when small enough), parsed with pymatgen on the "
                   "cluster; flags rising or oscillating energy, SCF hitting NELM, and converged forces.",
    "author": "cluster_monitor",
    "category": "vasp",
    "tags": ["vasp", "pymatgen", "vasprun", "forces", "relaxation"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["vasp"],
    "auto": False,
    "requires": {"local": [], "remote": {"python": ["pymatgen"]}},
    "installHint": {"remote": "pip install --user pymatgen   (or: conda install -c conda-forge pymatgen)"},
    "remote": {"script": "remote.py", "interpreter": "python", "timeout": 60},
    "settings": {
        "last_steps": {"type": "number", "default": 10, "description": "how many ionic steps to report"},
        "vasprun_max_mb": {"type": "number", "default": 50, "description": "read forces from vasprun.xml only when it is smaller than this (MB); big files are slow to parse"},
        "trend_tol": {"type": "number", "default": 0.001, "description": "energy changes smaller than this (eV) don't count as rising / oscillating"},
    },
}


def analyze(ctx):
    data = None
    for line in reversed(ctx["output"].splitlines()):
        if line.startswith("@@JSON "):
            data = json.loads(line[7:])
            break
    if data is None:
        return {"summary": {}, "findings": [finding("info", "no output from remote.py", "raw output: " + ctx["output"][-200:])]}
    opt, findings = ctx["options"], []
    tol = float(opt.get("trend_tol") or 1e-3)
    F = [x for x in data.get("F") or [] if isinstance(x, (int, float))]
    fmax = data.get("fmax") or []
    summary = {"ionic_steps": data.get("n_ionic"), "nsw": data.get("NSW"), "energy_F": F[-1] if F else None,
               "dE_last": (data.get("dE") or [None])[-1], "F_last_steps": F,
               "fmax": fmax[-1] if fmax else None, "fmax_steps": fmax, "vasprun_mb": data.get("vasprun_mb")}

    diffs = [b - a for a, b in zip(F, F[1:]) if abs(b - a) > tol]
    if len(diffs) >= 3 and all(d > 0 for d in diffs[-3:]):
        findings.append(finding("warn", f"energy has risen for the last 3 ionic steps ({F[-4]:.4f} -> {F[-1]:.4f} eV)",
                                "check the structure / POTIM; an unstable relaxation may need IBRION = 1 or a smaller step"))
    elif len(diffs) >= 5 and sum(1 for a, b in zip(diffs, diffs[1:]) if a * b < 0) >= 4:
        findings.append(finding("warn", f"energy is oscillating over the last {len(F)} ionic steps",
                                "consider a smaller POTIM or switching IBRION (2 <-> 1)"))
    nelm = data.get("NELM") or 60
    ne = data.get("n_elec") or []
    if ne and ne[-1] >= nelm:
        findings.append(finding("warn", f"the last ionic step used NELM = {nelm} electronic steps (SCF not converging)",
                                "try ALGO = All / Normal, a smaller AMIX, or a better starting point"))
    ediffg, done = data.get("EDIFFG"), False
    if fmax and isinstance(ediffg, (int, float)) and ediffg < 0:
        summary["fmax_target"] = abs(ediffg)
        if fmax[-1] <= abs(ediffg):
            done = True
            findings.append(finding("info", f"forces converged: max force {fmax[-1]} <= {abs(ediffg)} eV/A"))
    for k in ("oszicar_error", "vasprun_error", "incar_error"):
        if data.get(k):
            findings.append(finding("info", f"{k.split('_')[0]}: {data[k]}"))
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if done and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": {k: v for k, v in summary.items() if v not in (None, [], "")}, "findings": findings, "status": status}
