"""
本地存储：SQLite（Python 自带的 sqlite3，不用装任何东西）
=========================================================
dashboard 的两类数据放在两个 SQLite 文件里：
- waitlog/waitlog.sqlite：排队数据（jobs、QoS / 分区快照），要长期留着、会备份；
- .dashboard_cache.sqlite：页面数据的缓存（各集群上次的结果、读过的目录、ssh 记录），丢了也没关系，下次刷新就回来。

为什么用 SQLite：刷新时只写变了的行（以前每次刷新要整体重写几 MB 的 CSV / JSON，一次刷新写好几遍），
有事务（写到一半断电也不会坏），后台线程写的时候网页照样能读（WAL 模式）。
没有 sqlite3 的 Python（极少数自己编译的）或者 config.yaml 里 storage: files 时，退回原来的 CSV / JSON 文件，功能一样。

只用标准库。所有值按文本存（和 CSV 一样），列是固定的；加了新列会自动 ALTER TABLE 补上。
"""

import os
import threading

try:
    import sqlite3
except ImportError:  # 极少数 Python 编译时没带 sqlite3
    sqlite3 = None


def available():
    return sqlite3 is not None


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


class Store:
    """一个 SQLite 文件。一个连接 + 一把锁（几个刷新线程同时写也没问题）"""

    def __init__(self, path):
        if sqlite3 is None:
            raise RuntimeError("this Python has no sqlite3 module")
        self.path = path
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.columns = {}  # 表名 -> [列]

    # ---------------- 表 ----------------
    def table(self, name, columns, key=None):
        """建表（已经有就补上缺的列）。key = 主键列（upsert 用）"""
        with self.lock:
            have = [r[1] for r in self.db.execute(f"PRAGMA table_info({_q(name)})")]
            if not have:
                cols = ", ".join(f"{_q(c)} TEXT" for c in columns)
                pk = f", PRIMARY KEY ({', '.join(_q(k) for k in key)})" if key else ""
                self.db.execute(f"CREATE TABLE {_q(name)} ({cols}{pk})")
            else:
                for c in columns:
                    if c not in have:
                        self.db.execute(f"ALTER TABLE {_q(name)} ADD COLUMN {_q(c)} TEXT")
            self.columns[name] = list(columns)

    @staticmethod
    def _val(v):
        return "" if v is None else v if isinstance(v, str) else str(v)

    def _write(self, verb, name, rows):
        cols = self.columns[name]
        sql = f"{verb} INTO {_q(name)} ({', '.join(_q(c) for c in cols)}) VALUES ({', '.join('?' * len(cols))})"
        data = [[self._val(r.get(c)) for c in cols] for r in rows]
        if not data:
            return
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany(sql, data)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def upsert(self, name, rows):
        """按主键插入或整行替换"""
        self._write("INSERT OR REPLACE", name, rows)

    def append(self, name, rows):
        self._write("INSERT", name, rows)

    def select(self, name, where="", args=()):
        """-> [dict]，空值是 ""（和 csv.DictReader 一样）"""
        cols = self.columns[name]
        with self.lock:
            cur = self.db.execute(f"SELECT {', '.join(_q(c) for c in cols)} FROM {_q(name)} {where}", args)
            return [{c: ("" if v is None else v) for c, v in zip(cols, r)} for r in cur]

    def count(self, name):
        with self.lock:
            return self.db.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]

    # ---------------- 键值（缓存用：值是 JSON 文本） ----------------
    def kv_all(self):
        with self.lock:
            return dict(self.db.execute("SELECT key, value FROM kv"))

    def kv_write(self, put=None, delete=()):
        put = put or {}
        if not put and not delete:
            return
        with self.lock:
            self.db.execute("BEGIN")
            try:
                if put:
                    self.db.executemany("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", list(put.items()))
                if delete:
                    self.db.executemany("DELETE FROM kv WHERE key = ?", [(k,) for k in delete])
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def meta_get(self, key, default=None):
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else default

    def meta_set(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))

    def backup(self, dest):
        """一致的副本（SQLite 自己的 backup，写的时候也安全）"""
        with self.lock:
            out = sqlite3.connect(dest)
            try:
                self.db.backup(out)
            finally:
                out.close()

    def close(self):
        with self.lock:
            self.db.close()
