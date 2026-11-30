"""
天气 / 气候 / 海洋模式的状态（WRF / MITgcm / CESM / MPAS / NEMO）
==============================================================
特征表格式见 pluginapi.sig_remote。原文来源：WRF main/module_wrf_top.F、frame/module_wrf_error.F、
dyn_em/module_big_step_utilities_em.F；MITgcm eesupp/src/main.F、pkg/monitor/mon_solution.F；CESM / CIME CIME/case/case_run.py、
CMEPS esm.F90（CaseStatus 记着历次运行，只看最后一条）；MPAS src/framework/mpas_log.F（"Logging complete" 出错时也会打印，
所以用 "Critical error messages = 0"）；NEMO src/OCE/stpctl.F90、nemogcm.F90（output.abort* 文件 = 出事了）。
"""

from pluginapi import sig_analyze, sig_remote

SIGS = {
    "wrf": {"files": ["rsl.error.0000", "rsl.out.0000"],
            "done": r"SUCCESS COMPLETE (WRF|REAL_EM INIT)",
            "errors": [(r"FATAL CALLED", "WRF fatal error", "see the lines around 'FATAL CALLED FROM FILE' in rsl.error.0000")],
            "warns": [(r"points exceeded v_cfl", "vertical CFL exceeded", "smaller time_step (about 6 x dx in km), or w_damping = 1")]},
    "mitgcm": {"files": ["STDOUT.0000", "STDERR.0000", "output.txt"],
               "done": r"Execution ended Normally",
               "errors": [(r"ends with fatal Error|\*\*\* ERROR \*\*\*|ABNORMAL END:", "MITgcm error", "see the *** ERROR *** lines in STDERR.0000 / STDOUT.0000"),
                          (r"SOLUTION IS HEADING OUT OF BOUNDS", "solution is blowing up", "smaller deltaT, check CFL and viscosity")],
               "warns": [(r"\*\* WARNING \*\*", "MITgcm warnings", "see the ** WARNING ** lines")]},
    "cesm": {"files": ["CaseStatus"], "last_only": True,
             "done": r"case\.run success",
             "errors": [(r"case\.run error|Model did not complete", "CESM run failed", "see CaseStatus and cesm.log / cpl.log in the run directory")]},
    "mpas": {"files": ["log.*.out", "log.*.err"],
             "done": r"Critical error messages =\s+0",
             "errors": [(r"CRITICAL ERROR", "MPAS critical error", "see log.*.err")],
             "warns": [(r"^\s*ERROR: ", "MPAS errors", "see the ERROR lines in the log")]},
    "nemo": {"files": ["ocean.output", "run.stat"],
             "errors": [(r"E R R O R|stp_ctl", "NEMO error / blow-up", "see ocean.output; for stp_ctl: smaller rn_Dt, check forcing and initial state")],
             "warns": [(r"W A R N I N G", "NEMO warnings", "see the W A R N I N G blocks in ocean.output")],
             "error_files": ["output.abort*"]},
}

MANIFEST = {
    "name": "climate_status",
    "displayName": "Weather / climate / ocean models status",
    "version": "1.0.0",
    "description": "WRF, MITgcm, CESM, MPAS, NEMO: detection rules (added to job_type), finished normally?, fatal errors, "
                   "blow-ups and CFL warnings from rsl.error.0000, STDOUT.0000, CaseStatus, MPAS logs, ocean.output.",
    "author": "cluster_monitor",
    "category": "climate",
    "tags": ["wrf", "mitgcm", "cesm", "mpas", "nemo", "weather", "climate", "ocean", "termination", "cfl"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["cesm", "mitgcm", "mpas", "nemo", "wrf"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "detect": [
        {"type": "wrf", "files_any": ["rsl.error.0000", "wrfinput_d01", "wrfbdy_d01", "wrf.exe"]},
        {"type": "mitgcm", "files_all": ["data", "eedata"]},
        {"type": "cesm", "files_all": ["CaseStatus", "env_run.xml"]},
        {"type": "mpas", "files_any": ["namelist.atmosphere", "namelist.ocean", "namelist.init_atmosphere", "streams.atmosphere"]},
        {"type": "nemo", "files_any": ["namelist_cfg", "namelist_ref"]},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def remote(options):
    return sig_remote(SIGS, options)


def analyze(ctx):
    return sig_analyze(SIGS, ctx)
