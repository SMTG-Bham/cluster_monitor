"""项目规定：这几个文件只能用标准库（装在集群登录节点 / 新电脑上也能直接跑）"""

import ast
import os
import sys
import unittest

from tests.helpers import ROOT

STDLIB_ONLY = ["install.py", "configedit.py", "sshutil.py", "hpcjobs.py", "pluginapi.py", "storage.py"]
LOCAL = {"configedit", "sshutil", "i18n", "pluginapi", "storage"}  # 互相 import 可以（它们自己也是标准库写的）


@unittest.skipUnless(hasattr(sys, "stdlib_module_names"), "needs Python 3.10+")
class StdlibOnlyTest(unittest.TestCase):
    def test_imports(self):
        for name in STDLIB_ONLY:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else []
                for m in mods:
                    top = m.split(".")[0]
                    self.assertTrue(top in sys.stdlib_module_names or top in LOCAL, f"{name} imports {m}")


if __name__ == "__main__":
    unittest.main()
