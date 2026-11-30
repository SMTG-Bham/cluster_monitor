"""
网页（templates/index.html）：有 node 时
- 页面里的 JavaScript 语法没问题（node --check）
- 每个界面文字在 I18N.zh 和 I18N.en 里都有（项目规定：双语）
没装 node 就跳过。
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import ROOT

NODE = shutil.which("node")
HTML = os.path.join(ROOT, "templates", "index.html")


def scripts():
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    # Jinja 的 {{ x|tojson }} 换成一个 JS 值，node 才能读
    html = re.sub(r"\{\{.*?\}\}", '""', html)
    return re.findall(r"<script>(.*?)</script>", html, re.S)


@unittest.skipUnless(NODE, "needs node")
class FrontendTest(unittest.TestCase):
    def test_javascript_syntax(self):
        for i, js in enumerate(scripts()):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(js)
            try:
                p = subprocess.run([NODE, "--check", f.name], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, f"script {i}: {p.stderr[:800]}")
            finally:
                os.remove(f.name)

    def test_every_string_in_both_languages(self):
        js = max(scripts(), key=len)
        start = js.index("const I18N = {")
        end = js.index("\n};", start) + 3
        prog = js[start:end] + "\nconsole.log(JSON.stringify({zh: Object.keys(I18N.zh), en: Object.keys(I18N.en)}));"
        p = subprocess.run([NODE, "-e", prog], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[:800])
        keys = json.loads(p.stdout)
        zh, en = set(keys["zh"]), set(keys["en"])
        self.assertEqual(sorted(zh - en), [], "only in I18N.zh")
        self.assertEqual(sorted(en - zh), [], "only in I18N.en")

    def test_static_i18n_attributes_have_strings(self):
        """HTML 里 data-i18n="key" 用到的 key 都存在"""
        with open(HTML, encoding="utf-8") as f:
            html = f.read()
        used = set(re.findall(r'data-i18n(?:-html|-title|-ph)?="([A-Za-z0-9_]+)"', html))
        js = max(scripts(), key=len)
        start = js.index("const I18N = {")
        end = js.index("\n};", start) + 3
        prog = js[start:end] + "\nconsole.log(JSON.stringify(Object.keys(I18N.en)));"
        en = set(json.loads(subprocess.run([NODE, "-e", prog], capture_output=True, text=True).stdout))
        self.assertEqual(sorted(used - en), [])


if __name__ == "__main__":
    unittest.main()
