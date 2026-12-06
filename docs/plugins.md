# Plugins

[← README](../README.md) · [中文](zh/plugins.md)

Anything specific to one program (VASP, LAMMPS, OpenFOAM …) is a plugin, so the dashboard itself stays general.
Plugins are modelled on VS Code extensions: each one is a Python sub-package with a `MANIFEST` dict (category, tags,
settings, `depends`, `appliesTo`, requirements on your machine and on the cluster) and plain functions, found
dynamically in `plugins/`, `~/.config/hpcjobs/plugins/`, `plugin_dirs`, or pip packages (entry point group
`hpc_dashboard.plugins`). To write your own, see [plugins/README.md](../plugins/README.md).

## The plugin center

The **🧩 Plugins** button in the top bar opens the plugin center: search, plugins grouped by category, on / off
switches, settings as input fields (saved to `config.yaml`, effective immediately), dependencies and why a plugin is
inactive. Cluster-side requirements (e.g. `pymatgen`) are checked before each run and reported with the install
command; nothing is installed. A plugin's command runs under your cluster account: install only plugins you trust.

## Built in

- **Job type detection** (`job_type`): VASP (INCAR + POSCAR + POTCAR; KPOINTS optional), LAMMPS, CP2K, QE, Gaussian,
  ORCA, CASTEP, FHI-aims, ABINIT, Q-Chem, GROMACS, NWChem, SIESTA, and (via `fem_status`) Abaqus, CalculiX, ANSYS,
  LS-DYNA, Code_Aster, COMSOL, Elmer, OpenFOAM, and AMBER, NAMD, DL_POLY, CHARMM, Psi4, Molpro, Turbomole, OpenMolcas,
  GAMESS, xtb / CREST, CRYSTAL, DFTB+, Wannier90, LOBSTER, GULP, GPAW, Fluent, CFX, SU2, FDS, Code_Saturne, Nek5000, MOOSE,
  WRF, MITgcm, CESM, MPAS, NEMO (via `md_status`, `chem_status`, `solid_status`, `cfd_status`, `climate_status`), from file
  names plus signatures grepped in small files. Per-code plugins depend on it and run only on their type.
- **Per-code checks**: `vasp_status` (custodian-style error catalogue, SCF stuck at NELM, rising / positive energy,
  hung job, converged), `vasp_progress` (pymatgen on the cluster: energies and max forces), `lammps_status`
  (progress, thermo sparklines, ERROR catalogue, dangerous builds), `code_status` and `fem_status` (normal
  termination, errors, non-convergence for the other codes), and the same for the codes above.
- **Status icons** before the job state (green ✓ ok, yellow ! warning, red ✗ problem, grey ✓ finished), from a
  light check of running jobs' folders after each refresh (one extra ssh per cluster, cheap plugins only; switch
  `auto_check_running` in `job_type`) and from expanding a job. The agent API's `/jobs` has them as the `type` /
  `health` columns.
- The dashboard's own checks are plugins too: `dir_size`, `same_dir`, `near_timeout`, `slurm_release`.

## Carbon footprint

`carbon` estimates the energy and CO2e of your past jobs with the Green Algorithms method
(Lannelongue et al., *Adv. Sci.* 2021): cores × power per core × CPU usage + GPUs × TDP + requested memory × 0.3725 W/GB,
× PUE, × grid carbon intensity (default 144 gCO2e/kWh, UK DESNZ 2026). Shown under **Plugin reports** on the page and as
`GET /report?plugin=carbon&days=30` on the agent API. Set CPU power per core, threads per core and PUE per cluster in the
plugin center; it is a rough estimate. A timed-out job that a later job continues counts as normal, not wasted.
