"""
常见程序的通用状态（CP2K / Quantum ESPRESSO / Gaussian / ORCA / CASTEP / FHI-aims / ABINIT / Q-Chem / GROMACS / NWChem / SIESTA）
=================================================================================================================================
读最新的两个输出文件（*.out / *.log / *.pwo / *.castep / *.abo）的结尾，按 job_type 判出来的类型找：
正常结束的标志、报错、不收敛。每个程序一行 SIGS，想加程序或者改标志直接改这张表（或者自己写一个同样的插件）。
"""

import re
import shlex

from pluginapi import finding

# type: (正常结束, [(报错正则, 说明, 建议)], [(不收敛 / 警告正则, 说明, 建议)])
SIGS = {
    "cp2k": (r"PROGRAM ENDED AT", [(r"\*\*\* .*ABORT|CPASSERT failed", "CP2K aborted", "see the ABORT block in the output")],
             [(r"SCF run NOT converged", "SCF not converged", "more MAX_SCF, OT / smearing, better guess")]),
    "qe": (r"JOB DONE\.", [(r"Error in routine|%%%%%%%%%%", "QE error", "see the error block (routine name and message)")],
           [(r"convergence NOT achieved", "SCF not converged", "smaller mixing_beta, more electron_maxstep"),
            (r"No convergence has been achieved", "ph.x: not converged", "smaller alpha_mix, more niter_ph, tighter tr2_ph")]),
    "gaussian": (r"Normal termination of Gaussian", [(r"Error termination", "Gaussian error termination", "see the lines just above it in the .log")],
                 [(r"Convergence failure", "SCF convergence failure", "SCF=XQC / QC, or a better guess")]),
    "orca": (r"ORCA TERMINATED NORMALLY", [(r"ORCA finished by error termination|aborting the run|ERROR !!!", "ORCA error", "see the error message in the .out")],
             [(r"SCF NOT CONVERGED|The optimization did not converge", "not converged", "SlowConv / more iterations, check the geometry")]),
    "castep": (r"Total time\s*=", [(r"\bError\b|CASTEP has failed", "CASTEP error", "see the .castep / .err files")],
               [(r"SCF cycles performed but system has not reached", "SCF not converged", "more max_scf_cycles, smaller mixing")]),
    "fhi-aims": (r"Have a nice day", [(r"\* Error|ERROR", "FHI-aims error", "see the error in the output")],
                 [(r"SCF cycle not converged", "SCF not converged", "adjust mixing / occupation")]),
    "abinit": (r"Calculation completed", [(r"--- !ERROR", "ABINIT error", "see the ERROR block")],
               [(r"not enough SCF cycles to converge", "SCF not converged", "more nstep, adjust mixing")]),
    "qchem": (r"Thank you very much for using Q-Chem", [(r"Q-Chem fatal error|fatal error occurred", "Q-Chem fatal error", "see the message above it")],
              [(r"SCF failed to converge", "SCF not converged", "SCF_ALGORITHM = DIIS_GDM, more MAX_SCF_CYCLES")]),
    "gromacs": (r"Finished mdrun", [(r"Fatal error", "GROMACS fatal error", "see the 'Fatal error' block")],
                [(r"LINCS WARNING|SETTLE", "constraint warnings (system may blow up)", "smaller dt, check the topology / equilibration")]),
    "nwchem": (r"Total times\s+cpu", [(r"There is an error|An error occurred|NWChem error", "NWChem error", "see the error message")], []),
    "siesta": (r"Job completed", [(r"Stopping Program|ERROR", "SIESTA error", "see the error message")],
               [(r"SCF_NOT_CONV|SCF did not converge", "SCF not converged", "more MaxSCFIterations, smaller DM.MixingWeight")]),
}

MANIFEST = {
    "name": "code_status",
    "displayName": "Common codes status",
    "version": "1.0.0",
    "description": "CP2K, Quantum ESPRESSO, Gaussian, ORCA, CASTEP, FHI-aims, ABINIT, Q-Chem, GROMACS, NWChem, SIESTA: finished normally?, "
                   "errors and non-convergence from the end of the newest output files.",
    "author": "cluster_monitor",
    "category": "codes",
    "tags": ["abinit", "castep", "cp2k", "fhi-aims", "gaussian", "gromacs", "nwchem", "orca", "qchem", "qe", "siesta", "termination", "errors", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["abinit", "castep", "cp2k", "fhi-aims", "gaussian", "gromacs", "nwchem", "orca", "qchem", "qe", "siesta"],  # 和 SIGS 的键一致（下面有检查）；写成字面量，插件没开时不用 import 也能读
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"

ALL = "|".join(f"({x})" for done, errs, warns in SIGS.values() for x in [done] + [e[0] for e in errs] + [w[0] for w in warns])


def remote(options):
    n = int(options.get("tail_lines") or 400)
    return rf"""
now=$(date +%s)
for f in $(ls -t *.out *.log *.pwo *.castep *.abo 2>/dev/null | head -n 2); do
  echo "file $f $(( now - $(stat -c %Y "$f") ))"
  tail -n {n} "$f" | grep -aE {shlex.quote(ALL)} | tail -n 15 | sed 's/^/line /'
done
"""


def analyze(ctx):
    lines, files = [], []
    for ln in ctx["output"].splitlines():
        if ln.startswith("file "):
            parts = ln.split()
            files.append(f"{parts[1]} ({int(parts[2]) // 60} min ago)" if len(parts) >= 3 and parts[2].isdigit() else parts[1])
        elif ln.startswith("line "):
            lines.append(ln[5:])
    findings, done, seen = [], False, set()
    for t in ctx.get("types") or []:
        if t not in SIGS:
            continue
        ok, errs, warns = SIGS[t]
        done = done or any(re.search(ok, x) for x in lines)
        for rx, msg, hint in errs + warns:
            if msg not in seen and any(re.search(rx, x) for x in lines):
                seen.add(msg)
                findings.append(finding("error" if (rx, msg, hint) in errs else "warn", f"{t}: {msg}", hint))
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if done and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": {"files": ", ".join(files) or None, "finished_normally": done}, "findings": findings, "status": status}
