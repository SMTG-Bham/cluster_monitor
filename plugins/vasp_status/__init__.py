"""
VASP 状态（不需要任何依赖，直接读文件）
======================================
- OSZICAR：离子步数、最近几步（last_steps）的能量 / dE（网页上画成小折线）、每个离子步用了几个电子步
- 是否收敛：OUTCAR 结尾 grep "reached required accuracy"
- 错误：在 vasp.out（或最新的 *.out）和 OUTCAR 的结尾里找常见报错。报错和处理建议参考 custodian 的
  VaspErrorHandler（https://github.com/materialsproject/custodian），这里只提示、不自动改输入
- 还有：电子步一直顶到 NELM（SCF 不收敛）、能量连续上升（POTIM 太大）、能量变成正的、在跑但 OUTCAR 很久没写（卡住）

状态图标：在跑没问题 = ok，有警告 = warn，有错误 = error，已经收敛结束 = done。
"""

import re
import shlex

from pluginapi import finding, grep_catalog

MANIFEST = {
    "name": "vasp_status",
    "displayName": "VASP status",
    "version": "1.1.0",
    "description": "VASP without dependencies: last OSZICAR energies, converged or not, custodian-style error catalogue "
                   "(ZBRENT, EDDDAV, BRMIX, TET, symmetry, memory ...), SCF stuck at NELM, rising or positive energy, hung job.",
    "author": "cluster_monitor",
    "category": "vasp",
    "tags": ["vasp", "oszicar", "outcar", "custodian", "errors", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["vasp"],
    "auto": True,
    "requires": {"remote": {"commands": ["stat", "grep", "tail", "awk"]}},
    "settings": {
        "last_steps": {"type": "number", "default": 10, "description": "how many ionic steps of OSZICAR to show"},
        "stale_minutes": {"type": "number", "default": 120, "description": "warn when a running job's OUTCAR hasn't changed for this many minutes"},
        "rise_tol": {"type": "number", "default": 0.001, "description": "energy rises smaller than this (eV) are ignored"},
    },
}

# (正则, 级别, 说明, 处理建议)：参考 custodian VaspErrorHandler 的 error_msgs 和它通常的修法
CATALOG = [
    (r"ZBRENT: fatal (error|internal)", "error", "ZBRENT: line minimisation failed", "restart from CONTCAR; IBRION = 1, or smaller POTIM / EDIFF"),
    (r"EDDDAV.*ZHEGV|Error EDDDAV", "error", "EDDDAV: Davidson diagonalisation failed", "ALGO = All (or Normal), restart from CONTCAR, delete WAVECAR"),
    (r"WARNING in EDDRMM: call to ZHEGV failed", "warn", "EDDRMM: RMM-DIIS problems", "ALGO = Normal"),
    (r"BRMIX: very serious problems", "error", "BRMIX: charge mixing failed", "smaller AMIX / BMIX, or IMIX = 1; delete CHGCAR"),
    (r"Tetrahedron method fails|TETIRR|DENTET", "error", "tetrahedron method failed", "ISMEAR = 0 with small SIGMA, or more k-points"),
    (r"Sub-Space-Matrix is not hermitian", "warn", "subspace matrix not hermitian", "ALGO = Fast / Normal, or more bands"),
    (r"rotation matrix was not found|Found some non-integer element in rotation matrix|RHOSYG|POSMAP|internal error in subroutine PRICEL|point group operation missing|Inconsistent Bravais lattice",
     "error", "symmetry problem", "tighter SYMPREC (e.g. 1e-4) or ISYM = 0"),
    (r"Could not get correct shifts|HNFORM", "error", "k-point mesh / shift problem", "use a Gamma-centred k-mesh"),
    (r"REAL_OPTLAY|REAL_OPT: internal ERROR|ERROR RSPHER|SBESSELITER : nicht konvergent", "error", "real-space projection problem", "LREAL = .FALSE. (or Auto)"),
    (r"TOO FEW BANDS", "error", "too few bands", "increase NBANDS"),
    (r"triple product of the basis vectors", "error", "left-handed / degenerate cell", "fix the lattice vectors in POSCAR"),
    (r"BRIONS problems: POTIM should be increased", "warn", "BRIONS: POTIM too small", "increase POTIM"),
    (r"Routine ZPOTRF failed|ZPOTRF", "error", "ZPOTRF: overlap matrix not positive definite", "restart from CONTCAR with smaller POTIM, ISYM = 0; delete WAVECAR"),
    (r"lattice vectors is very long .* but AMIN", "warn", "very long lattice vector", "set AMIN = 0.01"),
    (r"PSSYEVX|ERROR in subspace rotation", "error", "subspace rotation failed", "ALGO = Normal"),
    (r"EDWAV: internal error, the gradient is not orthogonal", "error", "gradient not orthogonal", "ALGO = All / Normal, check NCORE"),
    (r"ERROR EDDIAG: Call to routine ZHEEV failed", "error", "ZHEEV failed", "ALGO = Exact or Normal"),
    (r"ELF: KPAR>1 not implemented", "error", "ELF with KPAR > 1", "KPAR = 1"),
    (r"plane wave coefficients changed", "error", "WAVECAR doesn't match", "delete WAVECAR"),
    (r"Error reading item", "error", "INCAR / input syntax error", "check the item named in the message"),
    (r"VERY BAD NEWS", "error", "VASP internal error (VERY BAD NEWS)", "check the lines around it in OUTCAR"),
    (r"[Oo]ut of memory|oom-kill|Killed|BAD TERMINATION OF ONE OF YOUR APPLICATION PROCESSES|exceeded memory",
     "error", "killed / out of memory", "more memory per task (fewer cores per node), or KPAR / NCORE / LREAL to cut memory"),
]
GREP = "|".join(f"({p})" for p, *_ in CATALOG)
GREP_Q = shlex.quote(GREP)


def remote(options):
    n = int(options.get("last_steps") or 10)
    return rf"""
now=$(date +%s)
if [ -f OUTCAR ]; then echo "outcar_age_s $((now - $(stat -c %Y OUTCAR)))"; fi
if [ -f INCAR ]; then grep -iE '^[[:space:]]*(NELM|IBRION|NSW|EDIFFG|POTIM)[[:space:]]*=' INCAR | sed 's/^/incar /'; fi
if [ -f OSZICAR ]; then
  echo "ionic_steps $(grep -c ' F=' OSZICAR)"
  grep ' F=' OSZICAR | tail -n {n} | sed 's/^/step /'
  awk '/^(DAV|RMM|CG|SDA|NONE):/{{c++}} / F=/{{print "nelec", c; c=0}} END{{print "nelec_now", c}}' OSZICAR | tail -n 6
fi
if [ -f OUTCAR ]; then tail -c 2000000 OUTCAR | grep -q 'reached required accuracy' && echo "converged yes"; fi
out=$(ls -t vasp.out *.out 2>/dev/null | head -n 1)
{{ [ -n "$out" ] && tail -n 300 "$out"; [ -f OUTCAR ] && tail -c 300000 OUTCAR; }} 2>/dev/null | grep -aE {GREP_Q} | tail -n 20 | sed 's/^/msg /'
"""


def analyze(ctx):
    out, summary, findings, F, dE, nelec, msgs, incar = ctx["output"], {}, [], [], [], [], [], {}
    for line in out.splitlines():
        key, _, val = line.partition(" ")
        if key == "outcar_age_s" and val.strip().lstrip("-").isdigit():
            summary["outcar_age_min"] = round(int(val) / 60)
        elif key == "ionic_steps" and val.strip().isdigit():
            summary["ionic_steps"] = int(val)
        elif key == "step":
            m = re.search(r"F=\s*([-+.\dEe]+).*?d E\s*=\s*([-+.\dEe]+)", val)
            if m:
                F.append(float(m.group(1)))
                dE.append(float(m.group(2)))
        elif key == "nelec" and val.strip().isdigit():
            nelec.append(int(val))
        elif key == "converged":
            summary["converged"] = True
        elif key == "msg":
            msgs.append(val)
        elif key == "incar":
            m = re.match(r"\s*(\w+)\s*=\s*([^\s!#;]+)", val)
            if m:
                incar[m.group(1).upper()] = m.group(2)
    if F:
        summary.update(energy_F=F[-1], last_dE=dE[-1], F_last_steps=F)
    summary.setdefault("converged", False)
    opt = ctx["options"]

    findings += grep_catalog(msgs, CATALOG)
    # SCF 一直顶到 NELM（custodian NonConvergingErrorHandler 看连续几步）
    try:
        nelm = int(float(incar.get("NELM", 60)))
    except ValueError:
        nelm = 60
    if len(nelec) >= 2 and all(x >= nelm for x in nelec[-2:]):
        findings.append(finding("warn", f"SCF hit NELM = {nelm} in the last {len(nelec[-2:])} ionic steps (electronic not converging)",
                                "ALGO = All / Normal, smaller AMIX, or a better starting point (custodian: NonConvergingErrorHandler)"))
    # 能量连续上升（custodian PotimErrorHandler）、能量为正（PositiveEnergyErrorHandler）
    tol = float(opt.get("rise_tol") or 1e-3)
    rises = [b - a for a, b in zip(F, F[1:])]
    if len(rises) >= 3 and all(r > tol for r in rises[-3:]):
        findings.append(finding("warn", f"energy rose for the last 3 ionic steps ({F[-4]:.4f} -> {F[-1]:.4f} eV)",
                                "smaller POTIM, or IBRION = 1 / 3 (custodian: PotimErrorHandler)"))
    if F and F[-1] > 0:
        findings.append(finding("error", f"positive energy ({F[-1]:.3f} eV): the calculation has probably gone wrong",
                                "check the structure; restart from a sane geometry, ALGO = Normal (custodian: PositiveEnergyErrorHandler)"))
    # 在跑但 OUTCAR 很久没写（custodian FrozenJobErrorHandler）
    age, stale = summary.get("outcar_age_min"), opt.get("stale_minutes", 120)
    if ctx["running"] and age is not None and age > stale:
        findings.append(finding("warn", f"running but OUTCAR has not changed for {age} min (> {stale})",
                                "check the node / output: it may be hung; scancel and restart from CONTCAR if so"))
    ended = ctx["jobs"] and not ctx["running"] and not any(j.get("state") in ("PENDING", "REQUEUED") for j in ctx["jobs"])
    if ended and F and not summary["converged"]:
        findings.append(finding("info", f"jobs here have ended but OUTCAR never reached the required accuracy ({summary.get('ionic_steps', len(F))} steps)",
                                "continue from CONTCAR if it timed out"))
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if summary["converged"] and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": summary, "findings": findings, "status": status}
