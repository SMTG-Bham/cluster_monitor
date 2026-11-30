"""
CFD / 工程程序的状态（ANSYS Fluent / ANSYS CFX / SU2 / FDS / Code_Saturne / Nek5000 / MOOSE）
==========================================================================================
和 fem_status 互补（fem_status 管 Abaqus、ANSYS MAPDL、OpenFOAM 等）。特征表格式见 pluginapi.sig_remote。
原文来源：Fluent 公开的 .trn 转录文件（含 ansys/example-data）；CFX 公开的 .out 文件和 Ansys 帮助页；SU2 SU2_CFD/src/drivers/CDriver.cpp；
FDS Source/main.f90；Code_Saturne src/base/cs_time_stepping.cpp、cs_base.cpp；Nek5000 core/comm_mpi.f（源码里就拼成 "occured"）；
MOOSE framework/src/executioners/FEProblemSolve.C、base/MooseError.C。
Fluent 没有固定的结束横幅，"solution is converged" 当作正常结束；CFX 出错后也会打印 "has finished"，所以先看报错。
"""

from pluginapi import sig_analyze, sig_remote

SIGS = {
    "fluent": {"files": ["*.trn", "*.out", "*.log"],
               "done": r"solution is converged",
               "errors": [(r"Divergence detected in AMG solver", "AMG solver diverged",
                           "lower under-relaxation / Courant number, check mesh quality and boundary conditions, better initialisation"),
                          (r"floating point exception", "floating point exception", "usually divergence: smaller time step / relaxation, check mesh and BCs")],
               "warns": [(r"turbulent viscosity limited to viscosity ratio|temperature limited to|absolute pressure limited to",
                          "variables being limited (solution unstable)", "check boundary conditions and mesh, lower relaxation"),
                         (r"reversed flow in [0-9]+ faces", "reversed flow at an outlet", "move the outlet further away or set backflow conditions"),
                         (r"Divergence detected - temporarily reducing Courant number", "divergence (Courant number reduced)", "lower the Courant number / time step")]},
    "cfx": {"files": ["*_[0-9][0-9][0-9].out", "*.out"],
            "done": r"CFD Solver finished:|results from this run of the (ANSYS )?CFX[- ]Solver have been written|run of the ANSYS CFX Solver has finished",
            "errors": [(r"ERROR #[0-9]+ has occurred in subroutine|An error has occurred in cfx5control", "CFX error", "see the ERROR box in the .out file")],
            "warns": [(r"Maximum number of outer iterations", "stopped at the maximum number of iterations (not converged)",
                       "more iterations, check the residual target / physical time scale")]},
    "su2": {"files": ["*.out", "*.log"],
            "done": r"Exit Success \(SU2_CFD\)",
            "errors": [(r"SU2 has diverged|Error in \"", "SU2 error / divergence", "see the error; for divergence lower the CFL number, check mesh and BCs")]},
    "fds": {"files": ["*.out", "*.err", "slurm-*.out"],
            "done": r"FDS completed successfully",
            "errors": [(r"Numerical Instability - FDS stopped|FDS was improperly set-up|Unrealizable mass density",
                        "FDS stopped with an error", "see the ERROR line; for instability: finer mesh / smaller time step, check the input")]},
    "code_saturne": {"files": ["run_solver.log", "RESU/*/run_solver.log", "listing"],
                     "done": r"END OF CALCULATION",
                     "errors": [(r"Fatal error|Error running the calculation", "Code_Saturne error", "see the 'error' file in the run directory")],
                     "error_files": ["error", "error_r*", "RESU/*/error"]},
    "nek5000": {"files": ["*.log", "logfile", "*.out"],
                "done": r"run successful: dying",
                "errors": [(r"an error occured: dying", "Nek5000 error", "see the lines just before it")]},
    "moose": {"files": ["*.log", "*.out"],
              "errors": [(r"\*\*\* ERROR \*\*\*|Solve failed and timestep already at or below dtmin", "MOOSE error", "see the *** ERROR *** block")],
              "warns": [(r"Solve Did NOT Converge!", "a solve did not converge (time step cut back)", "check nonlinear / linear tolerances and the preconditioner")]},
}

MANIFEST = {
    "name": "cfd_status",
    "displayName": "CFD / engineering codes status",
    "version": "1.0.0",
    "description": "ANSYS Fluent, ANSYS CFX, SU2, FDS, Code_Saturne, Nek5000, MOOSE: detection rules (added to job_type), finished / converged?, "
                   "divergence and fatal errors, limiter / reversed-flow warnings, from the newest output files.",
    "author": "cluster_monitor",
    "category": "fem",
    "tags": ["fluent", "cfx", "ansys", "su2", "fds", "code_saturne", "nek5000", "moose", "cfd", "engineering", "divergence", "convergence"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["cfx", "code_saturne", "fds", "fluent", "moose", "nek5000", "su2"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "detect": [
        {"type": "fluent", "files_any": ["*.cas", "*.cas.h5", "*.cas.gz", "*.trn"]},
        {"type": "cfx", "files_all": ["*.def", "*_[0-9][0-9][0-9].out"]},
        {"type": "su2", "grep": {"glob": ["*.cfg"], "regex": "^[[:space:]]*SOLVER[[:space:]]*=", "icase": True}},
        {"type": "fds", "files_any": ["*.fds"]},
        {"type": "code_saturne", "files_all": ["DATA", "SRC", "RESU"]},
        {"type": "code_saturne", "files_any": ["run_solver.log"]},
        {"type": "nek5000", "files_any": ["SESSION.NAME", "*.re2"]},
        {"type": "moose", "grep": {"glob": ["*.i"], "regex": "^[[:space:]]*\\[Executioner\\]"}},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def remote(options):
    return sig_remote(SIGS, options)


def analyze(ctx):
    return sig_analyze(SIGS, ctx)
