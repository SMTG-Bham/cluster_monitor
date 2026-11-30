"""测试共用：在临时目录里建配置和数据目录，再 import app（app 是模块级单例，一个测试进程只 import 一次）"""

import atexit
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CONFIG = """
clusters:
  - name: demo
    ssh_host: demo-host
  - name: demo2
    ssh_host: demo2-host
waitlog: true
wait_model: false
auto_refresh_minutes: 0
history_hours: 48
refresh_parallel: 4
"""

_app = None


def tmpdir():
    d = tempfile.mkdtemp(prefix="hpcdash-test-")
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    return d


def load_app():
    """临时目录里的配置 + 数据，import app（不启动服务、不 ssh）"""
    global _app
    if _app is None:
        d = tmpdir()
        with open(os.path.join(d, "config.yaml"), "w") as f:
            f.write(CONFIG)
        os.environ["HPCDASH_CONFIG"] = os.path.join(d, "config.yaml")
        os.environ["HPCDASH_DATA_DIR"] = d
        import app
        assert app.DATA_DIR == d, "app was imported before load_app()"
        _app = app
    return _app
