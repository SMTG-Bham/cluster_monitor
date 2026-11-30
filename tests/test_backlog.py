"""排队积压和最坏估计（backlog.worst_case）：小例子手算"""

import unittest

from tests.helpers import ROOT  # noqa: F401  （把仓库加进 sys.path）

import backlog  # noqa: E402


def model(running, pending, cap=10, idle=0, gpus=0):
    return {"wc": {"pending": pending, "running": running, "cpu_avail": {"p": cap}, "cpu_idle": {"p": idle},
                   "overlap": {"p": ["p"]}, "gpu_cards": {"p": gpus}}}


class WorstCaseTest(unittest.TestCase):
    def test_strict_order_full_walltime(self):
        # 10 核全占：一个 10 核 job 还剩 2 h。排队：a 要 10 核 5 h，b 要 4 核 1 h，c 要 6 核 3 h
        m = model([[["p"], 10, 0, 2.0]], {"a": {"cpus": 10, "gpus": 0, "limit_h": 5, "tasks": 1},
                                           "b": {"cpus": 4, "gpus": 0, "limit_h": 1, "tasks": 1},
                                           "c": {"cpus": 6, "gpus": 0, "limit_h": 3, "tasks": 1}})
        self.assertEqual(backlog.worst_case(m, ["a", "b", "c"], "p"), [0.0, 2.0, 7.0, 7.0])

    def test_idle_capacity_starts_now(self):
        m = model([], {"a": {"cpus": 4, "gpus": 0, "limit_h": 5, "tasks": 1}}, idle=10)
        self.assertEqual(backlog.worst_case(m, ["a"], "p"), [0.0, 0.0])

    def test_array_tasks_and_unknown_jobs(self):
        m = model([], {"arr": {"cpus": 5, "gpus": 0, "limit_h": 1, "tasks": 3}}, idle=10)
        # 3 个 task 各 5 核：前两个马上开始，第三个等 1 h；不认识的 job 不占时间
        self.assertEqual(backlog.worst_case(m, ["arr", "nope", "arr"], "p")[:3], [0.0, 1.0, 1.0])

    def test_job_bigger_than_partition_skipped(self):
        m = model([], {"huge": {"cpus": 99, "gpus": 0, "limit_h": 1, "tasks": 1}}, idle=10)
        self.assertEqual(backlog.worst_case(m, ["huge"], "p"), [0.0, 0.0])

    def test_no_model(self):
        self.assertIsNone(backlog.worst_case(None, ["a"], "p"))
        self.assertIsNone(backlog.worst_case({"stats": {}}, ["a"], "p"))

    def test_durations(self):
        self.assertEqual(backlog.parse_duration("1-00:00:00"), 24.0)
        self.assertEqual(backlog.parse_duration("2:30:00"), 2.5)
        self.assertEqual(backlog.parse_duration("UNLIMITED"), backlog.DEFAULT_TIMELIMIT_HOURS)


if __name__ == "__main__":
    unittest.main()
