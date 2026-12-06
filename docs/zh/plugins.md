# 插件

[← 返回 README](../../README.zh-CN.md) · [English](../plugins.md)

只跟某个程序有关的东西（VASP、LAMMPS、OpenFOAM……）都做成插件，dashboard 本身保持通用。插件参考 VS Code 的扩展：每个插件是一个 Python 子包，里面一个 `MANIFEST` 字典（类别、标签、设置项、`depends` 依赖、
`appliesTo` 适用类型、本机和集群上的依赖）和几个函数；从 `plugins/`、`~/.config/hpcjobs/plugins/`、`plugin_dirs`
和 pip 包（入口点 `hpc_dashboard.plugins`）动态加载。自己写插件见 [plugins/README.md](../../plugins/README.md)。

## 插件中心

顶栏的 **🧩 插件** 按钮打开插件中心：可以搜索，按类别分组，开关、直接改设置（写进 config.yaml，马上生效），显示依赖和没生效的原因。集群上的依赖（比如 pymatgen）运行前先检查，缺了给出安装命令，不会自动装。插件的命令用你的集群账户运行，只装信得过的。

## 自带的插件

- **判定 job 类型**（`job_type`）：VASP（INCAR + POSCAR + POTCAR，KPOINTS 可以没有）、LAMMPS、CP2K、QE、Gaussian、ORCA、CASTEP、
  FHI-aims、ABINIT、Q-Chem、GROMACS、NWChem、SIESTA，以及（`fem_status` 补充的）Abaqus、CalculiX、ANSYS、LS-DYNA、Code_Aster、
  COMSOL、Elmer、OpenFOAM，以及（`md_status`、`chem_status`、`solid_status`、`cfd_status`、`climate_status` 补充的）AMBER、NAMD、
  DL_POLY、CHARMM、Psi4、Molpro、Turbomole、OpenMolcas、GAMESS、xtb / CREST、CRYSTAL、DFTB+、Wannier90、LOBSTER、GULP、GPAW、
  Fluent、CFX、SU2、FDS、Code_Saturne、Nek5000、MOOSE、WRF、MITgcm、CESM、MPAS、NEMO；按文件名，加上在小文件里 grep 特征。各程序的插件依赖它，只对自己的类型运行。
- **各程序的检查**：`vasp_status`（参考 custodian 的报错表、电子步顶到 NELM、能量上升 / 为正、卡住、收敛）、`vasp_progress`（集群上用
  pymatgen：能量和最大受力）、`lammps_status`（进度、thermo 小折线、ERROR 表、dangerous builds）、`code_status` 和 `fem_status`
  （其他程序的正常结束、报错、不收敛），上面补充的程序也一样。
- **作业状态前的图标**（绿 ✓ 正常、黄 ! 警告、红 ✗ 有问题、灰 ✓ 已结束）：每次刷新后对在跑 job 的目录做一次轻量检查（每个集群多一次 ssh，只跑便宜的插件；`job_type` 的 `auto_check_running` 可以关），展开 job 时也会更新。agent 接口的 `/jobs` 里是 `type` / `health` 两列。
- dashboard 自带的检查也是插件：`dir_size`、`same_dir`、`near_timeout`、`slurm_release`。

## 碳足迹

`carbon` 按 Green Algorithms 的方法（Lannelongue 等，*Adv. Sci.* 2021）估计过去 job 的用电和碳排放：核数 × 每核功率 × CPU 使用率 + 卡数 × TDP + 申请的内存 × 0.3725 W/GB，再乘 PUE 和电网碳强度（默认 144 gCO2e/kWh，英国政府 DESNZ 2026）。页面上在"插件报告"里，agent 接口是 `GET /report?plugin=carbon&days=30`。每核功率、每核线程数、PUE 在插件中心按集群设；只是粗估。到时限但有后续 job 接着跑的不算白费。
