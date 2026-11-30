"""configedit：只改相关的行、注释保留、YAML 读回来一致"""

import unittest

import yaml

from tests.helpers import ROOT  # noqa: F401

import configedit  # noqa: E402

TEXT = """# my config
clusters:
  - name: young   # main cluster
    ssh_host: young
  - name: old
    ssh_host: old
auto_refresh_minutes: 0  # off
"""


class ConfigEditTest(unittest.TestCase):
    def test_set_top_value_keeps_comments(self):
        out = configedit.set_top_value(TEXT, "plugin_options", {"carbon": {"pue_by_cluster": "sulis=1.12"}})
        self.assertIn("# main cluster", out)
        self.assertIn("auto_refresh_minutes: 0  # off", out)
        self.assertEqual(yaml.safe_load(out)["plugin_options"]["carbon"]["pue_by_cluster"], "sulis=1.12")
        again = configedit.set_top_value(out, "plugin_options", {})
        self.assertFalse(yaml.safe_load(again).get("plugin_options"))  # 空 = 整项去掉

    def test_set_keys_on_one_cluster(self):
        out = configedit.set_keys(TEXT, "old", {"hidden_qos": ["a", "b"]})
        data = yaml.safe_load(out)
        self.assertEqual(data["clusters"][1]["hidden_qos"], ["a", "b"])
        self.assertNotIn("hidden_qos", data["clusters"][0])
        self.assertIn("# main cluster", out)


if __name__ == "__main__":
    unittest.main()
