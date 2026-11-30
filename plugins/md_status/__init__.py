"""
分子动力学程序的状态（AMBER / NAMD / DL_POLY / CHARMM）
======================================================
每个程序一行 SIGS（格式见 pluginapi.sig_remote）：读哪些输出文件的结尾、正常结束的标志、报错、警告。
标志和报错的原文都核对过程序源码或公开的输出文件（AMBER: AmberClassic src/msander；NAMD: src/*.C；
DL_POLY: gitlab.com/ccp5/dl-poly source/；CHARMM: 公开的输出文件）。不同版本可能不一样：认不出来只是没有图标。
"""

from pluginapi import sig_analyze, sig_remote

SIGS = {
    "amber": {"files": ["mdout", "*.mdout", "*.out", "mdinfo"],
              "done": r"Final Performance Info:|Total wall time:",
              "errors": [(r"Coordinate resetting \(SHAKE\) (cannot be|was not) accomplished", "SHAKE failed (system is blowing up)",
                          "usually bad energetics: check the structure / restraints, minimise and heat more gently, smaller dt")],
              "warns": [(r"vlimit exceeded for step", "vlimit exceeded (atoms too fast)", "system unstable: check minimisation / equilibration, smaller dt")]},
    "namd": {"files": ["*.log", "*.out"],
             "done": r"End of program|WallClock: .*CPUTime:",
             "errors": [(r"FATAL ERROR:", "NAMD fatal error", "see the FATAL ERROR line"),
                        (r"Atoms moving too fast", "atoms moving too fast (unstable)", "smaller timestep, better minimisation / equilibration"),
                        (r"Periodic cell has become too small for original patch grid", "periodic cell shrank too much",
                         "restart from the last restart file (rebuilds the patch grid)"),
                        (r"Margin is too small for", "margin too small", "restart from the last restart file, or increase margin")],
             "warns": [(r"(Low|High) global exclusion count", "global exclusion count changed",
                        "system unstable, or pairlistdist / cutoff wrong")]},
    "dl_poly": {"files": ["OUTPUT"],
                "done": r"run terminated after\s+[0-9]+\s+steps",
                "errors": [(r"error - ", "DL_POLY error", "see the 'error -' line (e.g. shake failed to converge, unknown directive)")],
                "warns": [(r"warning issued", "DL_POLY warnings", "see the warning lines in OUTPUT")]},
    "charmm": {"files": ["*.out", "*.log"],
               "done": r"NORMAL TERMINATION BY (END OF FILE|NORMAL STOP)",
               "errors": [(r"ABNORMAL TERMINATION|Execution terminated due to the detection of a fatal error", "CHARMM abnormal termination",
                           "find the most severe warning (level <= 0) above it")],
               "warns": [(r"LEVEL\s+-?[0-9]+ WARNING FROM", "CHARMM warnings", "level <= 0 is severe; see 'MOST SEVERE WARNING WAS AT LEVEL'")]},
}

MANIFEST = {
    "name": "md_status",
    "displayName": "MD codes status",
    "version": "1.0.0",
    "description": "AMBER (pmemd / sander), NAMD, DL_POLY, CHARMM: detection rules (added to job_type), finished normally?, "
                   "fatal errors (SHAKE failure, atoms moving too fast ...) and instability warnings from the newest output files.",
    "author": "cluster_monitor",
    "category": "md",
    "tags": ["amber", "pmemd", "sander", "namd", "dl_poly", "charmm", "molecular dynamics", "md", "termination"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["amber", "charmm", "dl_poly", "namd"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat"]}},
    "detect": [
        {"type": "amber", "files_any": ["*.prmtop", "*.parm7"]},
        {"type": "amber", "grep": {"glob": ["*.in", "*.mdin", "mdin"], "regex": "^[[:space:]]*&cntrl", "icase": True}},
        {"type": "namd", "grep": {"glob": ["*.conf", "*.namd"], "regex": "^[[:space:]]*(structure|parameters)[[:space:]]", "icase": True}},
        {"type": "dl_poly", "files_all": ["CONTROL", "FIELD", "CONFIG"]},
        {"type": "charmm", "grep": {"glob": ["*.inp", "*.str"], "regex": "^[[:space:]]*bomlev[[:space:]]|^[[:space:]]*read[[:space:]]+(rtf|para|psf)", "icase": True}},
    ],
    "settings": {"tail_lines": {"type": "number", "default": 400, "description": "how many lines at the end of each output file to search"}},
}
assert sorted(MANIFEST["appliesTo"]) == sorted(SIGS), "MANIFEST appliesTo must list the SIGS keys"


def remote(options):
    return sig_remote(SIGS, options)


def analyze(ctx):
    return sig_analyze(SIGS, ctx)
