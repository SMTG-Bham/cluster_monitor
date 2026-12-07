"""
Slurm 解析里和"空闲到底能不能用"有关的部分（不连集群）：
- 节点状态：维护中（maint、带 $）、预约中、drain 的算用不了；带 - / plnd 的是 Slurm 留给优先级更高的排队 job 的
- 有每节点数据（sinfo -N）时，分区的核数 / 节点数按每节点重算：分区汇总把维护节点上的核也算成空闲
- 新交一个 job 在每个分区前面排着几个（网页上金色填充的快慢）
"""

import unittest

from tests.helpers import load_app

load_app()
from schedulers import slurm  # noqa: E402

# node|partition|gres|gres_used|state|cpus A/I/O/T（PGPU 那条 sinfo -N）
NODES = [
    "c01|cpu*|(null)|(null)|alloc|80/0/0/80",
    "c02|cpu*|(null)|(null)|mix|40/40/0/80",
    "c03|cpu*|(null)|(null)|maint|0/80/0/80",          # 一年期的维护预约：sinfo 汇总里算空闲
    "c04|cpu*|(null)|(null)|drain$|0/0/80/80",
    "c05|cpu*|(null)|(null)|idle-|0/80/0/80",          # 整台空着，但留给别人了
    "g01|gpu|gpu:a100:8|gpu:a100:6|mix-|50/14/0/64",
    "g02|gpu|gpu:a100:8|gpu:a100:2|mix|8/56/0/64",
    "g03|gpu|gpu:a100:8|gpu:a100:0|idle$|0/64/0/64",
]


class NodeStateTest(unittest.TestCase):
    def test_node_avail(self):
        for st, want in [("alloc", "ok"), ("mix", "ok"), ("idle~", "ok"), ("maint", "down"), ("drain$", "down"),
                         ("idle$", "down"), ("resv", "down"), ("down*", "down"), ("mix-", "planned"),
                         ("idle-", "planned"), ("plnd", "planned")]:
            self.assertEqual(slurm.node_avail(st), want, st)

    def test_cpu_counts_leave_out_maintenance_and_planned(self):
        c = slurm.cpu_counts(NODES)["cpu"]
        self.assertEqual(c["cpus"], {"alloc": 120, "idle": 40, "planned": 80, "other": 160, "total": 400})
        self.assertEqual(c["nodes"], {"alloc": 2, "idle": 0, "planned": 1, "other": 2, "total": 5})

    def test_gpu_counts_planned_and_maintenance(self):
        g = slurm.gpu_counts(NODES)["gpu"]
        self.assertEqual({k: g[k] for k in ("alloc", "idle", "planned", "other", "total")},
                         {"alloc": 8, "idle": 6, "planned": 2, "other": 8, "total": 24})

    def test_partitions_use_per_node_counts(self):
        sections = {"PART": ["cpu*|up|1-00:00:00|3/2/0/5|120/280/0/400", "gpu|up|2-00:00:00|2/1/0/3|58/134/0/192"],
                    "PGPU": NODES}
        rows = {r["name"]: r for r in slurm.Slurm.__new__(slurm.Slurm).parse_partitions(sections)}
        self.assertEqual(rows["cpu"]["cpus"]["idle"], 40)      # 汇总说 280，真能用的只有 c02 的 40 个
        self.assertEqual(rows["cpu"]["cpus"]["planned"], 80)
        self.assertEqual(rows["gpu"]["gpus"]["idle"], 6)


class NewJobRankTest(unittest.TestCase):
    def sections(self, mine_pending=True):
        # %i|%r|%u|%Y|%A|%B|%F|%J|%P|%Q|%S|%n
        rows = ["2001|cpu|bob|5000|100|0|4000|100|0|800|0|normal",
                "2002|cpu|carol|3000|100|0|2000|100|0|800|0|normal",
                "2003|cpu|bob|1000|100|0|100|100|0|700|0|normal",
                "2004|gpu|carol|4000|100|0|3000|100|0|800|0|normal"]
        if mine_pending:
            rows.append("1002|cpu|alice|2500|100|0|1500|100|0|800|0|normal")
        return {"SSHARE": ["proj|alice|1|0.5|1000|0.4|0.4|0.3|0.75"], "SPRIO_W": ["1000|0|10000|1000|0|1000|0"],
                "SPRIO": rows, "PDREASON": ["1002|Priority", "2001|Resources", "2002|Priority", "2003|Priority", "2004|Priority"]}

    def test_from_my_queued_job(self):
        jobs = {"1002": {"state": "PENDING"}}
        nj = slurm.parse_fairshare(self.sections(), jobs)["new_job"]
        self.assertEqual(nj["cpu"], {"priority": 2400, "ahead": 2})     # 2500 − 排队时长 100；bob 5000、carol 3000 在前
        # gpu 没有我的 job：我的 fairshare 1500 + 别人除 fairshare / 排队时长以外的中位数（100 + 800 = 900）
        self.assertEqual(nj["gpu"], {"priority": 2400, "ahead": 1})
        # 排队实际看什么：别人的 job 之间 fairshare 差 4000 / 2000 / 100 / 3000，QoS 只差 800 / 700，其余一样
        ob = slurm.parse_fairshare(self.sections(), jobs)["order_by"]
        self.assertEqual(ob[0][0], "fairshare")
        self.assertGreater(ob[0][1], 0.9)
        self.assertEqual({k for k, _ in ob}, {"fairshare", "qos"})

    def test_without_my_jobs_uses_sshare(self):
        nj = slurm.parse_fairshare(self.sections(mine_pending=False), {})["new_job"]
        # FairShare 系数 0.3 × 权重 10000 = 3000，加 cpu 里别人其余各项的中位数 900
        self.assertEqual(nj["cpu"], {"priority": 3900, "ahead": 1})


if __name__ == "__main__":
    unittest.main()
