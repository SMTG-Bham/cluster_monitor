"""
量子化学程序的状态（Psi4 / Molpro / Turbomole / OpenMolcas / GAMESS(US) / xtb + CREST）
=====================================================================================
和 code_status 一样是一张特征表（格式见 pluginapi.sig_remote），只是这些程序的输出文件名各不相同。
原文核对过源码或公开的输出文件：Psi4 psi4/extras.py；Molpro cclib 测试数据 + ARC trsh.py；Turbomole turbomoleio 测试数据
+ 手册 7.8 §5.1.2（jobex 的 converged / not.converged 文件）；OpenMolcas data/landing.src、warnings.h；GAMESS cclib 测试数据；
xtb src/mctc/error.f90、geoopt_driver.f90（.xtboptok / NOT_CONVERGED 文件），CREST src/sigterm.f90。
xtb 的"正常结束"写在 stderr：Slurm 的 .err / slurm-*.out 也会读。
"""

from pluginapi import sig_analyze, sig_remote

SIGS = {
    "psi4": {"files": ["output.dat", "*.out"],
             "done": r"Psi4 exiting successfully",
             "errors": [(r"Psi4 encountered an error", "Psi4 error", "see the error message / traceback above it")],
             "warns": [(r"Could not converge .* in [0-9]+ iterations", "not converged", "more maxiter, a better guess, damping / level shift")]},
    "molpro": {"files": ["*.out", "*.log"],
               "done": r"Molpro calculation terminated",
               "errors": [(r"^\s*\? Error|GLOBAL ERROR fehler", "Molpro error", "see the '? Error' block and '? The problem occurs in'"),
                          (r"insufficient memory available", "not enough memory", "raise memory (memory,N,m) or ask for more"),
                          (r"Basis library exhausted", "basis set not found", "check the basis name for every element")],
               "warns": [(r"No convergence", "not converged", "more iterations (maxit), better starting orbitals")]},
    "turbomole": {"files": ["job.last", "*.out", "*.log", "*.err"],
                  "done": r"\*\*\*\*\s+\w+\s+:\s+all done|ended normally",
                  "errors": [(r"ended abnormally", "Turbomole program ended abnormally", "see the lines above it in the output / stderr")],
                  "warns": [(r"did not converge|convergence criteria cannot be satisfied", "not converged", "more iterations ($scfiterlimit), damping / orbital shift")],
                  "done_files": ["converged"], "warn_files": ["not.converged"]},
    "openmolcas": {"files": ["*.log", "*.out"],
                   "done": r"Happy landing",
                   "errors": [(r"User input error|Calculation terminated due to memory problems|Floating point exception|Non-zero return code",
                               "OpenMolcas error", "see the module output before '--- Stop Module'")],
                   "warns": [(r"_RC_NOT_CONVERGED_|Convergence problem|No convergence after", "not converged",
                              "more iterations, better starting orbitals / active space")]},
    "gamess": {"files": ["*.log", "*.out"],
               "done": r"EXECUTION OF GAMESS TERMINATED NORMALLY",
               "errors": [(r"EXECUTION OF GAMESS TERMINATED -ABNORMALLY-|quit unexpectedly", "GAMESS abnormal termination", "see the error just above it"),
                          (r"MEMORY REQUEST EXCEEDS AVAILABLE MEMORY", "not enough memory", "raise MWORDS / MEMDDI"),
                          (r"INPUT HAS AT LEAST ONE SPELLING OR LOGIC MISTAKE", "input error", "fix the input group named above it")],
               "warns": [(r"SCF IS UNCONVERGED, TOO MANY ITERATIONS", "SCF not converged", "more MAXIT, damping / SOSCF, a better guess")]},
    "xtb": {"files": ["*.out", "*.log", "*.err", "slurm-*.out"],
            "done": r"normal termination of xtb|finished run on|CREST terminated normally",
            "errors": [(r"abnormal termination of xtb|CREST terminated abnormally", "xtb / CREST abnormal termination", "see the error just above it"),
                       (r"Self consistent charge iterator did not converge", "SCC did not converge", "try --etemp, a better geometry, or more --iterations")],
            "warns": [(r"Geometry optimization did not converge", "optimisation not converged", "more --cycles, or restart from xtbopt.xyz"),
                      (r"SHAKE did not converge|MD run terminated ABNORMALLY", "MD problem", "smaller time step, check the SHAKE settings")],
            "done_files": [".xtboptok"], "warn_files": ["NOT_CONVERGED"]},
}

MANIFEST = {
    "name": "chem_status",
    "displayName": "Quantum chemistry codes status",
    "version": "1.0.0",
    "description": "Psi4, Molpro, Turbomole, OpenMolcas, GAMESS(US), xtb / CREST: detection rules (added to job_type), finished normally?, "
                   "errors and non-convergence from the newest output files and marker files (jobex converged / not.converged, .xtboptok).",
    "author": "cluster_monitor",
    "category": "codes",
    "tags": ["psi4", "molpro", "turbomole", "openmolcas", "molcas", "gamess", "xtb", "crest", "quantum chemistry", "termination", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["gamess", "molpro", "openmolcas", "psi4", "turbomole", "xtb"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "detect": [
        {"type": "psi4", "grep": {"glob": ["input.dat", "*.in", "*.dat"], "regex": "^[[:space:]]*molecule[[:space:]]*[A-Za-z0-9_]*[[:space:]]*\\{"}},
        {"type": "psi4", "grep": {"glob": ["*.py"], "regex": "^[[:space:]]*import psi4|^[[:space:]]*from psi4 import"}},
        {"type": "molpro", "grep": {"glob": ["*.inp", "*.com", "*.in"], "regex": "^[[:space:]]*geometry[[:space:]]*=[[:space:]]*\\{", "icase": True}},
        {"type": "turbomole", "files_all": ["control", "coord"]},
        {"type": "openmolcas", "grep": {"glob": ["*.input", "*.inp", "*.in"], "regex": "^[[:space:]]*&(GATEWAY|SEWARD|SCF|RASSCF|CASPT2|SLAPAF)", "icase": True}},
        {"type": "gamess", "grep": {"glob": ["*.inp"], "regex": "^[[:space:]]*\\$CONTRL", "icase": True}},
        {"type": "xtb", "files_any": ["xtbrestart", "xtbopt.xyz", "crest_conformers.xyz", ".xtboptok"]},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def remote(options):
    return sig_remote(SIGS, options)


def analyze(ctx):
    return sig_analyze(SIGS, ctx)
