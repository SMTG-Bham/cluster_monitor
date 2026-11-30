"""
测试用的假 Slurm 集群：替换 app.run_ssh，按命令里要的 @@段 返回写好的输出。不连任何集群。

用户是 alice（"我"），别人是 bob / carol。分区 cpu（12 节点 × 64 核）和 gpu（2 节点 × 4 卡 a100）。
"""

import re

ME = "alice"
NOW = "2026-11-30T10:00:00"

SECTIONS = {
    "VERSION": ["slurm 23.02.7"],
    # %i|%P|%j|%u|%T|%M|%l|%D|%R|%q|%V|%S|%C|%b|%Z|%Q|%E|%m
    "SQUEUE": [
        "1001|cpu|relax_a|alice|RUNNING|1:00:00|2-00:00:00|1|node01|normal|2026-11-30T08:00:00|2026-11-30T09:00:00|64|N/A|/home/alice/proj/a|1000|(null)|4000M",
        "1002|cpu|relax_b|alice|PENDING|0:00|1-00:00:00|1|(Priority)|normal|2026-11-30T09:30:00|N/A|64|N/A|/home/alice/proj/b|900|(null)|4000M",
        "1003|cpu|relax_c|alice|PENDING|0:00|1-00:00:00|1|(Dependency)|normal|2026-11-30T09:31:00|N/A|64|N/A|/home/alice/proj/a|900|afterany:1001(unfulfilled)|4000M",
        "1004|cpu|relax_d|alice|PENDING|0:00|1-00:00:00|1|(JobHeldUser)|normal|2026-11-30T09:32:00|N/A|64|N/A|/home/alice/proj/d|0|(null)|4000M",
        "1005|gpu|md_gpu|alice|RUNNING|2:00:00|2-00:00:00|1|gnode01|normal|2026-11-30T07:00:00|2026-11-30T08:00:00|8|gres:gpu:a100:1|/home/alice/proj/g|1000|(null)|16G",
    ],
    # JobID,JobName,State,Partition,QOS,NodeList,Elapsed,Timelimit,Submit,Start,End,ReqTRES,Eligible,WorkDir,ExitCode
    "SACCT": [
        "990|old_ok|COMPLETED|cpu|normal|node02|10:00:00|1-00:00:00|2026-11-29T08:00:00|2026-11-29T09:00:00|2026-11-29T19:00:00|billing=64,cpu=64,mem=250G,node=1|2026-11-29T08:00:00|/home/alice/proj/old|0:0",
        "991|old_fail|FAILED|cpu|normal|node03|1:00:00|1-00:00:00|2026-11-29T08:00:00|2026-11-29T09:00:00|2026-11-29T10:00:00|billing=64,cpu=64,mem=250G,node=1|2026-11-29T08:00:00|/home/alice/proj/fail|1:0",
        "1001|relax_a|RUNNING|cpu|normal|node01|01:00:00|2-00:00:00|2026-11-30T08:00:00|2026-11-30T09:00:00|Unknown|billing=64,cpu=64,mem=250G,node=1|2026-11-30T08:00:00|/home/alice/proj/a|0:0",
    ],
    "SACCT_EFF": ["990|320:00:00||64", "990.batch|||64", "990.0|00:00:01|120000M|64", "991|10:00:00||64"],
    "LOAD": ["   10 normal|cpu|RUNNING", "   40 normal|cpu|PENDING", "    6 normal|gpu|RUNNING", "    3 normal|gpu|PENDING"],
    "PART": ["cpu*|up|2-00:00:00|10/2/0/12|640/128/0/768", "gpu|up|2-00:00:00|2/0/0/2|16/112/0/128"],
    "PINFO": [
        "PartitionName=cpu AllowGroups=ALL AllowAccounts=ALL AllowQos=ALL Default=YES MaxTime=2-00:00:00 State=UP TotalCPUs=768 TotalNodes=12",
        "PartitionName=gpu AllowGroups=ALL AllowAccounts=ALL AllowQos=ALL Default=NO MaxTime=2-00:00:00 State=UP TotalCPUs=128 TotalNodes=2",
    ],
    "PGPU": ["gnode01|gpu|gpu:a100:4|gpu:a100:3|mix|8/56/0/64", "gnode02|gpu|gpu:a100:4|gpu:a100:3|mix|8/56/0/64"],
    "SDIAG": ["Last depth cycle: 120", "Last queue length: 300"],
    "ASSOC": ["normal"],
    "QOS": ["normal|20|50|2-00:00:00|cpu=512"],
    "SSHARE": ["proj|alice|1|0.5|1000|0.4|0.4|0.3|0.75"],
    "SPRIO_W": ["1000|0|10000|1000|0|1000|0"],
    # %i|%r|%u|%Y|%A|%B|%F|%J|%P|%Q|%S|%n：别人 3 个排在 cpu、1 个在 gpu
    "SPRIO": [
        "2001|cpu|bob|5000|100|0|4000|100|0|800|0|normal",
        "2002|cpu|carol|3000|100|0|2000|100|0|800|0|normal",
        "1002|cpu|alice|2500|100|0|1500|100|0|800|0|normal",
        "2003|cpu|bob|1000|100|0|100|100|0|700|0|normal",
        "2004|gpu|carol|4000|100|0|3000|100|0|800|0|normal",
    ],
    "PDREASON": ["1002|Priority", "1003|Dependency", "1004|JobHeldUser", "2001|Resources", "2002|Priority", "2003|Priority", "2004|Priority"],
    "ME": [ME],
    "BL_NODES": [f"node{i:02d}|cpu*|(null)" for i in range(1, 13)] + ["gnode01|gpu|gpu:a100:4", "gnode02|gpu|gpu:a100:4"],
    "BL_CAPS": ["cpu*|640/128/0/768", "gpu|16/112/0/128"],
    # %i|%P|%T|%C|%b|%l|%L|%u|%a
    "BL_JOBS": [
        "1001|cpu|RUNNING|64|N/A|2-00:00:00|1-23:00:00|alice|proj",
        "3001|cpu|RUNNING|576|N/A|1-00:00:00|2:00:00|bob|projb",
        "2001|cpu|PENDING|256|N/A|1-00:00:00|1-00:00:00|bob|projb",
        "2002|cpu|PENDING|64|N/A|12:00:00|12:00:00|carol|projc",
        "1002|cpu|PENDING|64|N/A|1-00:00:00|1-00:00:00|alice|proj",
        "2003|cpu|PENDING|64|N/A|4:00:00|4:00:00|bob|projb",
        "1005|gpu|RUNNING|8|gres:gpu:a100:1|2-00:00:00|1-22:00:00|alice|proj",
        "3002|gpu|RUNNING|8|gres:gpu:a100:2|1-00:00:00|5:00:00|carol|projc",
        "2004|gpu|PENDING|8|gres:gpu:a100:1|1-00:00:00|1-00:00:00|carol|projc",
    ],
}


class FakeSSH:
    """app.run_ssh 的替身：fake = FakeSSH(); app.run_ssh = fake"""

    def __init__(self, sections=None, fail_hosts=()):
        self.sections = sections or SECTIONS
        self.fail_hosts = set(fail_hosts)
        self.calls = []

    def __call__(self, host, cmd, timeout):
        self.calls.append((host, cmd))
        if host in self.fail_hosts:
            return False, "", "ssh: connect to host failed"
        out = []
        for name in re.findall(r"echo @@([A-Z_]+);", cmd):
            out.append(f"@@{name}")
            if name in self.sections:
                out.extend(self.sections[name])
            else:
                out.append(f"@@ERR {name}")
        out.append("@@END")
        return True, "\n".join(out) + "\n", ""
