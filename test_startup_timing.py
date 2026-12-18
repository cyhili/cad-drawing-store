# -*- coding: utf-8 -*-
"""测量启动各步骤耗时"""
import os, sys, time, sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

DB_PATH = r"D:\tools\CAD\CAD图纸库.db"

def measure(label, func):
    t0 = time.time()
    result = func()
    dt = time.time() - t0
    print(f"  {label}: {dt:.3f}s")
    return result

print(f"数据库: {DB_PATH}")
print(f"大小: {os.path.getsize(DB_PATH) / (1024**3):.1f} GB")
print()

print("=== 各步骤耗时 ===")

conn = measure("1. sqlite3.connect", lambda: sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False))

measure("2. PRAGMA journal_mode=WAL", lambda: conn.execute("PRAGMA journal_mode=WAL").fetchone())
measure("3. PRAGMA busy_timeout", lambda: conn.execute("PRAGMA busy_timeout=10000"))
measure("4. PRAGMA cache_size", lambda: conn.execute("PRAGMA cache_size=-65536"))
measure("5. PRAGMA foreign_keys", lambda: conn.execute("PRAGMA foreign_keys=OFF"))

from cad_core import SCHEMA_V2
measure("6. executescript(SCHEMA_V2)", lambda: conn.executescript(SCHEMA_V2))
measure("7. commit", lambda: conn.commit())

measure("8. is_v1_db检查", lambda: conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drawings'").fetchone())

measure("9. stats: COUNT versions + SUM", lambda: conn.execute(
    "SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(stored_size),0) FROM versions").fetchone())

measure("10. stats: COUNT contents WHERE blob NOT NULL", lambda: conn.execute(
    "SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(stored_size),0) FROM contents WHERE blob IS NOT NULL").fetchone())

measure("11. stats: COUNT contents WHERE blob NULL", lambda: conn.execute(
    "SELECT COUNT(*) FROM contents WHERE blob IS NULL").fetchone())

measure("12. stats: COUNT files deleted=0", lambda: conn.execute(
    "SELECT COUNT(*) FROM files WHERE deleted=0").fetchone())

measure("13. stats: COUNT files deleted=1", lambda: conn.execute(
    "SELECT COUNT(*) FROM files WHERE deleted=1").fetchone())

measure("14. stats: GROUP BY kind", lambda: conn.execute(
    "SELECT kind, COUNT(*) FROM versions GROUP BY kind").fetchall())

measure("15. stats: SUM delta saved", lambda: conn.execute(
    "SELECT COALESCE(SUM(v.size - v.stored_size),0) FROM versions v WHERE v.kind='delta'").fetchone())

measure("16. list_files查询", lambda: conn.execute(
    """SELECT f.file_id, f.filename, f.project, f.ext, f.category, f.created_time, f.updated_time,
               v.version_no, v.md5_hash, v.size, v.stored_size, v.kind, v.created_time AS version_time,
               (SELECT COUNT(*) FROM versions vv WHERE vv.file_id=f.file_id)
        FROM files f LEFT JOIN versions v ON v.version_id=f.current_version_id
        WHERE f.deleted=0
        ORDER BY f.created_time DESC, f.file_id LIMIT 100 OFFSET 0""").fetchall())

measure("17. DISTINCT projects", lambda: conn.execute(
    "SELECT DISTINCT project FROM files WHERE project IS NOT NULL AND project != '' LIMIT 20").fetchall())

measure("18. PRAGMA wal_checkpoint(TRUNCATE)", lambda: conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())

conn.close()
print()
print("完成")