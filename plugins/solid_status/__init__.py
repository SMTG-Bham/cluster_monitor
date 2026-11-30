"""
固体 / 材料计算和后处理程序的状态（CRYSTAL / DFTB+ / Wannier90 / LOBSTER / GULP / GPAW）
=====================================================================================
特征表（格式见 pluginapi.sig_remote）。原文来源：CRYSTAL aiida-crystal17 的 KNOWN_ERRORS 和测试输出 + CRYSTAL17 手册；
DFTB+ src/dftbp/io/message.F90、main.F90；Wannier90 src/wannier_prog.F90、io.F90；LOBSTER pymatgen 的 Lobsterout；
GULP aiida-gulp 测试输出；GPAW gpaw/scf.py、ase/utils/timing.py。
CRYSTAL 出错后也会打印 TERMINATION，所以先看报错（有报错就不算正常结束）。
"""

from pluginapi import sig_analyze, sig_remote

SIGS = {
    "crystal": {"files": ["*.out", "*.log"],
                "done": r"E{10} TERMINATION",
                "errors": [(r"ERROR \*\*\*\*|SCF abnormal end|BASIS SET LINEARLY DEPENDENT|UNIT CELL NOT NEUTRAL|FORMAT ERROR IN INPUT DECK",
                            "CRYSTAL error", "see the 'ERROR ****' line (routine and reason)")],
                "warns": [(r"SCF ENDED - TOO MANY CYCLES", "SCF not converged", "more MAXCYCLE (default 50), FMIXING / ANDERSON / BROYDEN, LEVSHIFT"),
                          (r"OPT END - FAILED|CONVERGENCE TESTS UNSATISFIED", "geometry optimisation not converged",
                           "restart from the last geometry with more MAXCYCLE")]},
    "dftbplus": {"files": ["*.out", "*.log", "detailed.out"],
                 "done": r"DFTB\+ running times",
                 "errors": [(r"^ERROR!", "DFTB+ error", "see the '-> ' message after ERROR!")],
                 "warns": [(r"SCC is NOT converged", "SCC not converged", "more MaxSCCIterations, a different Mixer, electronic temperature"),
                           (r"Geometry did NOT converge", "geometry not converged", "more MaxSteps, restart from geo_end.gen")]},
    "wannier90": {"files": ["*.wout", "*.werr"],
                  "done": r"All done: wannier90 exiting|nnkp written",
                  "errors": [(r"Exiting\.{7}", "Wannier90 stopped with an error", "see the message in <seed>.werr / .wout")]},
    "lobster": {"files": ["lobsterout"],
                "done": r"finished in",
                "warns": [(r"abs\. charge spilling:\s+([5-9]|[1-9][0-9])\.[0-9]+%", "charge spilling >= 5%",
                           "the projection basis does not fit well: try another basis (basisfunctions) or check the VASP run"),
                          (r"^WARNING:", "LOBSTER warnings", "see the WARNING lines in lobsterout")]},
    "gulp": {"files": ["*.gout", "*.out"],
             "done": r"Job Finished at",
             "errors": [(r"!! ERROR", "GULP error", "see the '!! ERROR' line")],
             "warns": [(r"Conditions for a minimum have not been satisfied|Too many failed attempts to optimise|Maximum number of function calls has been reached",
                        "optimisation not converged", "restart from the last structure; more cycles, or switch_minimiser")]},
    "gpaw": {"files": ["*.txt", "*.out", "*.log", "*.err"],
             "done": r"Max RSS:|^Memory usage:",
             "errors": [(r"KohnShamConvergenceError|Traceback \(most recent call last\)", "GPAW error", "see the traceback")],
             "warns": [(r"Did not converge!", "SCF did not converge", "see the tips GPAW prints: more maxiter, mixer, occupations, more bands"),
                       (r"Not enough bands for", "not enough bands", "increase nbands")]},
}

MANIFEST = {
    "name": "solid_status",
    "displayName": "Solid-state / post-processing codes status",
    "version": "1.0.0",
    "description": "CRYSTAL, DFTB+, Wannier90, LOBSTER, GULP, GPAW: detection rules (added to job_type), finished normally?, "
                   "errors, SCF / geometry non-convergence, LOBSTER charge spilling, from the newest output files.",
    "author": "cluster_monitor",
    "category": "codes",
    "tags": ["crystal", "dftb+", "dftbplus", "wannier90", "lobster", "gulp", "gpaw", "solid state", "termination", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["crystal", "dftbplus", "gpaw", "gulp", "lobster", "wannier90"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "detect": [
        {"type": "crystal", "files_any": ["*.d12", "*.d3", "fort.34"]},
        {"type": "dftbplus", "files_any": ["dftb_in.hsd", "dftb_pin.hsd"]},
        {"type": "wannier90", "files_any": ["*.wout", "*.amn", "*.mmn"]},
        {"type": "wannier90", "grep": {"glob": ["*.win"], "regex": "^[[:space:]]*num_wann", "icase": True}},
        {"type": "lobster", "files_any": ["lobsterin"]},
        {"type": "gulp", "files_any": ["*.gin", "*.gout"]},
        {"type": "gpaw", "grep": {"glob": ["*.py"], "regex": "from gpaw import|GPAW\\("}},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def remote(options):
    return sig_remote(SIGS, options)


def analyze(ctx):
    return sig_analyze(SIGS, ctx)
