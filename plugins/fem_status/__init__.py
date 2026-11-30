"""
有限元 / CFD 程序的状态（Abaqus / CalculiX / ANSYS MAPDL / LS-DYNA / Code_Aster / COMSOL / Elmer / OpenFOAM）
=========================================================================================================
这个插件也演示怎么给 job_type 补判定规则：MANIFEST["detect"] 里的规则会并进 job_type 的规则表
（这个插件开着时才生效）。

每个程序一行 SIGS：去哪些文件里找（通配符，取最新的一个）、正常结束的标志、报错、警告。
结束标志、报错的写法来自各程序常见的输出，不同版本可能不一样：认不出来时只是没有图标，不会误报"出错"之外的东西。
想加程序或改标志，改这张表（或者复制这个插件改成你自己的）。
"""

import re
import shlex

from pluginapi import finding

# type: (输出文件通配符, 正常结束, [(报错正则, 说明, 建议)], [(警告正则, 说明, 建议)])
SIGS = {
    "abaqus": (["*.sta", "*.msg", "*.log"], r"THE ANALYSIS HAS COMPLETED SUCCESSFULLY|COMPLETED$",
               [(r"\*\*\*ERROR|exited with errors?|THE ANALYSIS HAS NOT BEEN COMPLETED", "Abaqus error", "see ***ERROR in the .msg / .dat file"),
                (r"TOO MANY ATTEMPTS MADE FOR THIS INCREMENT|Time increment required is less than the minimum",
                 "increment cut back to the minimum (not converging)", "check contact / material / boundary conditions; smaller initial increment")],
               [(r"EXCESSIVE DISTORTION|NEGATIVE EIGENVALUE", "excessive distortion / negative eigenvalues", "check mesh quality and stability")]),
    "calculix": (["*.sta", "*.cvg", "*.out", "*.log"], r"Job finished",
                 [(r"\*ERROR", "CalculiX error", "see the *ERROR line"),
                  (r"increment size smaller than minimum|too many cutbacks", "not converging (increment below minimum)", "smaller initial increment, check contact / BCs")],
                 [(r"\*WARNING", "CalculiX warning", "see the *WARNING lines")]),
    "ansys": (["*.out", "file.err", "*.err", "*.log"], r"ANSYS RUN COMPLETED|NUMBER OF ERROR\s+MESSAGES ENCOUNTERED=\s*0\b",
              [(r"\*\*\* ERROR \*\*\*", "MAPDL error", "see the *** ERROR *** block"),
               (r"Solution not converged|solution is not converged", "solution not converged", "more substeps, check contact / material")],
              [(r"\*\*\* WARNING \*\*\*", "MAPDL warnings", "see the *** WARNING *** blocks")]),
    "lsdyna": (["d3hsp", "messag", "*.out", "*.log"], r"N o r m a l\s+t e r m i n a t i o n",
               [(r"E r r o r\s+t e r m i n a t i o n|\*\*\* Error", "LS-DYNA error termination", "see the *** Error lines in d3hsp / messag"),
                (r"negative volume", "negative volume (element inverted)", "smaller timestep scale (TSSFAC), hourglass control, mesh quality")],
               [(r"\*\*\* Warning", "LS-DYNA warnings", "see the *** Warning lines")]),
    "code_aster": (["*.mess", "*.out", "*.log"], r"EXECUTION_CODE_ASTER_EXIT_\S*=0|<I> <FIN> ARRET NORMAL",
                   [(r"<F>|<S>|<E>|EXECUTION_CODE_ASTER_EXIT_\S*=[1-9]", "Code_Aster error (<F>/<S>/<E>)", "see the boxed message in the .mess file"),
                    (r"NON CONVERGENCE|ECHEC DE LA CONVERGENCE", "not converging", "more iterations / smaller time steps (DEFI_LIST_INST with cutting)")],
                   [(r"<A>", "Code_Aster alarms (<A>)", "see the <A> boxes in the .mess file")]),
    "comsol": (["*.log", "*.out"], r"Total time:|Saving model",
               [(r"^\s*(Error|Exception):|ERROR:", "COMSOL error", "see the error / exception in the batch log"),
                (r"Failed to find a solution|Nonlinear solver did not converge", "solver did not converge", "check the study steps, mesh, initial values")],
               [(r"^\s*Warning:", "COMSOL warnings", "see the warnings in the batch log")]),
    "elmer": (["*.log", "*.out"], r"ELMER SOLVER FINISHED",
              [(r"ERROR::", "Elmer error", "see the ERROR:: line"),
               (r"Nonlinear System did not converge|Failed convergence tolerances", "nonlinear system did not converge", "more nonlinear iterations, relaxation")],
              [(r"WARNING::", "Elmer warnings", "see the WARNING:: lines")]),
    "openfoam": (["log.*", "*.log", "*.out"], r"^End\s*$",
                 [(r"FOAM FATAL (IO )?ERROR|Floating point exception|sigFpe", "OpenFOAM fatal error", "see the FOAM FATAL ERROR block; for FPE: smaller deltaT, mesh quality (checkMesh), schemes"),
                  (r"Maximum number of iterations exceeded", "linear solver hit maxIter", "check fvSolution tolerances / relaxation")],
                 [(r"Courant Number mean: \S+ max: ([1-9][0-9]|[0-9]{3,})", "Courant number > 10", "smaller deltaT or adjustTimeStep yes / maxCo"),
                  (r"bounding \w+, min: -", "bounding (negative values clipped)", "check boundary conditions, schemes, mesh")]),
}

MANIFEST = {
    "name": "fem_status",
    "displayName": "FEM / CFD codes status",
    "version": "1.0.0",
    "description": "Abaqus, CalculiX, ANSYS MAPDL, LS-DYNA, Code_Aster, COMSOL, Elmer, OpenFOAM: detection rules (added to job_type), "
                   "finished normally?, errors, non-convergence and common warnings from the newest output files.",
    "author": "cluster_monitor",
    "category": "fem",
    "tags": ["abaqus", "ansys", "calculix", "code_aster", "comsol", "elmer", "lsdyna", "openfoam", "fem", "cfd", "finite element", "termination", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["abaqus", "ansys", "calculix", "code_aster", "comsol", "elmer", "lsdyna", "openfoam"],  # 和 SIGS 的键一致（下面有检查）；写成字面量，插件没开时不用 import 也能读
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    # 补给 job_type 的规则（格式同 job_type 的 CATALOG）
    "detect": [
        {"type": "abaqus", "files_any": ["*.odb", "*.msg"]},
        {"type": "abaqus", "grep": {"glob": ["*.inp"], "regex": "^\\*\\*.*Abaqus|^\\*Heading", "icase": True}},
        {"type": "calculix", "files_any": ["*.frd", "*.cvg"]},
        {"type": "ansys", "files_any": ["file.err", "*.rst", "*.db"]},
        {"type": "ansys", "grep": {"glob": ["*.dat", "*.inp", "*.mac", "*.ans"], "regex": "^[[:space:]]*/(PREP7|SOLU)", "icase": True}},
        {"type": "lsdyna", "files_any": ["d3hsp", "d3plot"]},
        {"type": "lsdyna", "grep": {"glob": ["*.k", "*.key", "*.dyn"], "regex": "^\\*KEYWORD", "icase": True}},
        {"type": "code_aster", "files_any": ["*.comm", "*.export", "*.mess"]},
        {"type": "comsol", "files_any": ["*.mph"]},
        {"type": "elmer", "files_any": ["*.sif", "ELMERSOLVER_STARTINFO"]},
        {"type": "openfoam", "files_all": ["system/controlDict"]},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def _union(t):
    globs, done, errs, warns = SIGS[t]
    return "|".join(f"({x})" for x in [done] + [e[0] for e in errs] + [w[0] for w in warns])


def remote(options):
    n = int(options.get("tail_lines") or 400)
    out = ["now=$(date +%s)"]
    for t, (globs, *_rest) in SIGS.items():
        # 只给判出来的类型读文件（$HPC_JOB_TYPE 由 job_type 设好）；每个通配符取最新的一个文件
        files = " ".join(globs)
        out.append(
            f'case " $HPC_JOB_TYPE " in *" {t} "*) '
            f'for f in $(for g in {files}; do ls -t -- $g 2>/dev/null | head -n 1; done | sort -u); do '
            f'[ -f "$f" ] || continue; echo "file {t} $f $(( now - $(stat -c %Y "$f") ))"; '
            f'tail -n {n} -- "$f" | grep -aE {shlex.quote(_union(t))} | tail -n 15 | sed "s/^/line {t} /"; done;; esac')
    return "\n".join(out)


def analyze(ctx):
    lines, files = {}, []
    for ln in ctx["output"].splitlines():
        parts = ln.split(" ", 2)
        if parts[0] == "file" and len(parts) == 3:
            name, _, age = parts[2].rpartition(" ")
            files.append(f"{name} ({int(age) // 60} min ago)" if age.isdigit() else parts[2])
        elif parts[0] == "line" and len(parts) == 3:
            lines.setdefault(parts[1], []).append(parts[2])
    findings, done = [], False
    for t, got in lines.items():
        if t not in SIGS:
            continue
        _, ok, errs, warns = SIGS[t]
        done = done or any(re.search(ok, x) for x in got)
        for level, table in (("error", errs), ("warn", warns)):
            for rx, msg, hint in table:
                hit = next((x for x in got if re.search(rx, x)), None)
                if hit:
                    findings.append(finding(level, f"{t}: {msg} — {hit.strip()[:120]}", hint))
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if done and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": {"files": ", ".join(files) or None, "finished_normally": done}, "findings": findings, "status": status}
