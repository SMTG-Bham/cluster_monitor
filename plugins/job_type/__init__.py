"""
判定 job 是什么计算（VASP / LAMMPS / CP2K / QE / Gaussian / ORCA / CASTEP / FHI-aims / ABINIT / Q-Chem / GROMACS …）
====================================================================================================================
判出来的类型给后面按程序检查的插件用（它们的 MANIFEST 写 "appliesTo": ["vasp"]，并 "depends": ["job_type"]）。

两种规则（参考 pymatgen 各 io 模块认文件的方式）：
- 按文件名：files_all（全都要有）/ files_any（有一个就行），可以用通配符。比如 VASP = INCAR + POSCAR + POTCAR
  （KPOINTS 不要求：INCAR 里用 KSPACING 时没有 KPOINTS）
- 增强（deep，默认开）：在小于 grep_max_kb 的文件里 grep 特征，给 LAMMPS 这种输入输出文件名不固定的用。
  比如 LAMMPS 的 log 第一行 'LAMMPS ('、输入里的 units / atom_style / pair_style，CP2K 的 &FORCE_EVAL

别的插件可以在自己的 MANIFEST["detect"] 里补充规则（格式和下面 CATALOG 一样）。

还管"刷新后自动检查在跑的 job"（auto_check_running）：打开时，每次刷新完再 ssh 一次，只看在跑 job 的目录、
只跑标了 "auto" 的便宜插件（每个集群最多 auto_max_dirs 个目录），作业状态前就能显示 ✓ / ! / ✗。
"""

import shlex

MANIFEST = {
    "name": "job_type",
    "displayName": "Job type detection",
    "version": "1.0.0",
    "description": "Works out what a job is (VASP, LAMMPS, CP2K, Quantum ESPRESSO, Gaussian, ORCA, CASTEP, FHI-aims, ABINIT, "
                   "Q-Chem, GROMACS, NWChem, SIESTA ...) from file names, plus signatures grepped in small files. "
                   "Per-code plugins depend on it. Also runs the cheap checks on running jobs after each refresh (status icons).",
    "author": "cluster_monitor",
    "category": "general",
    "tags": ["detect", "type", "vasp", "lammps", "cp2k", "qe", "gaussian", "orca", "pymatgen"],
    "kind": "folder",
    "exports": True,
    "auto": True,
    "markers": ["*"],
    "settings": {
        "deep": {"type": "boolean", "default": True, "description": "also grep signatures in small files (LAMMPS-style codes with free-form file names)"},
        "grep_max_kb": {"type": "number", "default": 100, "description": "only grep files smaller than this (KB)"},
        "auto_check_running": {"type": "boolean", "default": True,
                               "description": "after each refresh, run the cheap checks on running jobs' folders (one extra ssh per cluster) to show status icons"},
        "auto_max_dirs": {"type": "number", "default": 20, "description": "at most this many running folders per cluster for the automatic check"},
    },
}

# type, 以及 files_all / files_any（通配符）或 grep: {glob: [...], regex: ERE, icase: bool}
CATALOG = [
    {"type": "vasp", "files_all": ["INCAR", "POSCAR", "POTCAR"]},
    {"type": "vasp", "files_any": ["OUTCAR", "OSZICAR", "vasprun.xml"]},
    {"type": "lammps", "files_any": ["log.lammps"]},
    {"type": "lammps", "grep": {"glob": ["*.log", "*.out", "log.*"], "regex": "^LAMMPS \\("}},
    {"type": "lammps", "grep": {"glob": ["in.*", "*.in", "*.lmp", "*.lammps", "*.inp"],
                                "regex": "^[[:space:]]*(units|atom_style|pair_style|read_data|read_restart)[[:space:]]"}},
    {"type": "cp2k", "files_any": ["*-1.ener", "*-pos-1.xyz", "*-RESTART.wfn"]},
    {"type": "cp2k", "grep": {"glob": ["*.inp", "*.in"], "regex": "^[[:space:]]*&FORCE_EVAL", "icase": True}},
    {"type": "qe", "grep": {"glob": ["*.in", "*.pwi", "*.inp"], "regex": "^[[:space:]]*&CONTROL", "icase": True}},
    {"type": "qe", "grep": {"glob": ["*.out", "*.log", "*.pwo"], "regex": "Program PWSCF"}},
    {"type": "qe", "grep": {"glob": ["*.in", "*.inp"], "regex": "^[[:space:]]*&(inputph|inputpp|projwfc|dos|bands|path)", "icase": True}},
    {"type": "gaussian", "files_any": ["*.gjf"]},
    {"type": "gaussian", "grep": {"glob": ["*.com"], "regex": "^[[:space:]]*#[pPnNtT]?[[:space:]]"}},
    {"type": "gaussian", "grep": {"glob": ["*.log", "*.out"], "regex": "Entering Gaussian System|Gaussian, Inc\\."}},
    {"type": "orca", "grep": {"glob": ["*.out", "*.log"], "regex": "O   R   C   A"}},
    {"type": "orca", "grep": {"glob": ["*.inp"], "regex": "^[[:space:]]*\\*[[:space:]]*xyzfile|^[[:space:]]*%pal"}},
    {"type": "castep", "files_all": ["*.cell", "*.param"]},
    {"type": "fhi-aims", "files_all": ["control.in", "geometry.in"]},
    {"type": "abinit", "files_any": ["*.abi", "*.abo"]},
    {"type": "qchem", "grep": {"glob": ["*.in", "*.qcin", "*.inp"], "regex": "^[[:space:]]*\\$molecule", "icase": True}},
    {"type": "gromacs", "files_any": ["*.tpr", "*.mdp"]},
    {"type": "nwchem", "files_any": ["*.nw"]},
    {"type": "siesta", "files_any": ["*.fdf"]},
]


def _q(pat):
    return pat if any(c in pat for c in "*?[") else shlex.quote(pat)


def _exists(pat):
    # __hx（remote() 开头定义）：shell 自己展开通配符再 [ -e ]，不 fork（几十条规则 × 几十个目录，ls 会慢）
    return f"__hx {_q(pat)}"


def rule_test(rule, opts):
    """一条规则 -> (shell 判断, 证据说明)；deep 关掉时 grep 规则不用"""
    if rule.get("files_all"):
        return " && ".join(_exists(p) for p in rule["files_all"]), "files:" + "+".join(rule["files_all"])
    if rule.get("files_any"):
        return "{ " + " || ".join(_exists(p) for p in rule["files_any"]) + "; }", "files:" + "|".join(rule["files_any"])
    g = rule.get("grep")
    if g and opts.get("deep", True):
        names = " -o ".join(f"-name {shlex.quote(x)}" for x in g["glob"])
        kb = int(opts.get("grep_max_kb") or 100)
        flags = "-lE" + ("i" if g.get("icase") else "")
        # 先看有没有这种文件（不 fork），有才 find + grep
        test = (f'__hx {" ".join(_q(x) for x in g["glob"])} && '
                f'[ -n "$(find . -maxdepth 1 -type f -size -{kb}k \\( {names} \\) -print0 2>/dev/null '
                f'| xargs -0 -r grep {flags} -m 1 -- {shlex.quote(g["regex"])} 2>/dev/null | head -n 1)" ]')
        return test, "signature:" + g["regex"][:40]
    return None, None


def remote(options, registry=None):
    rules = CATALOG + (registry.detect_rules() if registry else [])
    lines = ['__hx() { for __f in "$@"; do [ -e "$__f" ] && return 0; done; return 1; }', 'T=""']
    for r in rules:
        test, ev = rule_test(r, options)
        if not test:
            continue
        t = shlex.quote(r["type"])
        lines.append(f'case " $T " in *" {r["type"]} "*) ;; *) if {test}; then T="$T {r["type"]}"; '
                     f"printf 'type %s %s\\n' {t} {shlex.quote(ev)}; fi;; esac")
    lines.append('echo "@@TYPES $T"')
    return "\n".join(lines)


def analyze(ctx):
    types, ev = [], []
    for line in ctx["output"].splitlines():
        if line.startswith("type "):
            parts = line.split(" ", 2)
            if len(parts) >= 2:
                types.append(parts[1])
                ev.append(" ".join(parts[1:]))
    return {"summary": {"types": " ".join(dict.fromkeys(types)) or "unknown", "evidence": "; ".join(ev)}, "findings": []}
