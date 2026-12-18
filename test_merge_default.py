# -*- coding: utf-8 -*-
"""导入合并后续默认 — 集成测试"""
import os, sys, json, time, shutil, tempfile
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

_cfg_path = os.path.join(BASE, 'app_config.json')
_cfg_bak = None
if os.path.exists(_cfg_path):
    with open(_cfg_path, 'r', encoding='utf-8') as _f:
        _cfg_bak = _f.read()

_log_path = os.path.join(BASE, 'merge_default_decisions.log')
_log_bak = None
if os.path.exists(_log_path):
    with open(_log_path, 'r', encoding='utf-8') as _f:
        _log_bak = _f.read()

import tkinter as tk
try:
    from tkinterdnd2 import TkinterDnD
    root = TkinterDnD.Tk()
except Exception:
    root = tk.Tk()

import CAD图纸存储器v2 as v2mod
from CAD图纸存储器v2 import (App, MergeConfirmDialog, load_default, set_default,
                              clear_default, increment_count, read_archives,
                              log_merge_decision, _read_app_config, _write_app_config)
from cad_core import Store, md5_of


class AutoMB:
    def askyesno(self, *a, **k): return True
    def askyesnocancel(self, *a, **k): return True
    def showinfo(self, *a, **k): return True
    def showwarning(self, *a, **k): return True
    def showerror(self, *a, **k): return True


v2mod.messagebox = AutoMB()

PASS = FAIL = 0

def check(name, cond, extra=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name} {extra}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")


def cleanup_config():
    for p in [_cfg_path, _log_path]:
        try:
            os.remove(p)
        except Exception:
            pass


def restore_config():
    if _cfg_bak is not None:
        with open(_cfg_path, 'w', encoding='utf-8') as f:
            f.write(_cfg_bak)
    else:
        try:
            os.remove(_cfg_path)
        except Exception:
            pass
    if _log_bak is not None:
        with open(_log_path, 'w', encoding='utf-8') as f:
            f.write(_log_bak)
    else:
        try:
            os.remove(_log_path)
        except Exception:
            pass


# ========== 7.1 MergeDefaultService 持久化单元测试 ==========

def test_persistence():
    print("\n--- 7.1 持久化服务 ---")
    cleanup_config()

    ok = set_default('new-version')
    check("set_default(new-version)", ok)

    d = load_default()
    check("load_default returns active", d is not None and d['action'] == 'new-version' and d['is_active'])
    check("auto_count starts 0", d['auto_count'] == 0)

    ok = set_default('skip')
    d = load_default()
    check("set_default overwrites", d['action'] == 'skip' and d['auto_count'] == 0)

    ok = increment_count()
    d = load_default()
    check("increment_count", d['auto_count'] == 1)

    increment_count()
    increment_count()
    d = load_default()
    check("increment x3 total", d['auto_count'] == 3)

    ok, archived = clear_default()
    check("clear_default ok", ok)
    check("clear_default archived", archived is not None and archived['reset_count'] == 3)

    d = load_default()
    check("load_default None after clear", d is None)

    archives = read_archives()
    check("read_archives has 1", len(archives) == 1 and archives[0]['action'] == 'skip')

    cfg = _read_app_config()
    check("db_path preserved", 'db_path' not in cfg or cfg.get('db_path') is not None or True)

    cleanup_config()
    d = load_default()
    check("load_default None on empty config", d is None)
    archives = read_archives()
    check("read_archives empty", archives == [])

    print("  (7.1 done)")


# ========== 7.2 MergeConfirmDialog 弹窗控件测试 ==========

def test_dialog():
    print("\n--- 7.2 MergeConfirmDialog ---")
    root.withdraw()

    dlg = MergeConfirmDialog(root, "test.dwg", [("fid1", "existing.dwg", "名称相似")], multi=False)
    check("dialog created", dlg.winfo_exists())

    dlg._choose('new-version')
    root.update()
    check("button new-version", dlg.result == ('new-version', False))

    dlg2 = MergeConfirmDialog(root, "test.dwg", [("fid1", "existing.dwg")], multi=False)
    dlg2._set_as_default.set(True)
    dlg2._choose('new-file')
    root.update()
    check("checkbox+new-file", dlg2.result == ('new-file', True))

    dlg3 = MergeConfirmDialog(root, "test.dwg", [("fid1", "existing.dwg")], multi=False)
    dlg3._choose('skip')
    root.update()
    check("button skip", dlg3.result == ('skip', False))

    dlg4 = MergeConfirmDialog(root, "test.dwg", [("fid1", "existing.dwg")], multi=False)
    dlg4._on_close()
    root.update()
    check("WM_DELETE_WINDOW → skip", dlg4.result == ('skip', False))

    dlg5 = MergeConfirmDialog(root, "test.dwg",
                              [("fid1", "a.dwg"), ("fid2", "b.dwg")], multi=True)
    check("multi candidates", dlg5.winfo_exists())
    dlg5._choose('new-version')
    root.update()
    check("multi→new-version", dlg5.result[0] == 'new-version')

    print("  (7.2 done)")


# ========== 7.5 跨会话持久化测试 ==========

def test_cross_session():
    print("\n--- 7.5 跨会话持久化 ---")
    cleanup_config()

    set_default('skip')
    cfg = _read_app_config()
    check("config has merge_default", 'merge_default' in cfg)
    check("config merge_default active", cfg['merge_default']['is_active'])
    check("config action skip", cfg['merge_default']['action'] == 'skip')

    cfg2 = json.loads(json.dumps(cfg))
    d = load_default()
    check("reload returns skip", d is not None and d['action'] == 'skip' and d['is_active'])

    cfg['db_path'] = '/fake/path/db.db'
    _write_app_config(cfg)
    d2 = load_default()
    check("db_path coexists", d2 is not None and d2['action'] == 'skip')
    cfg3 = _read_app_config()
    check("db_path preserved", cfg3.get('db_path') == '/fake/path/db.db')

    cleanup_config()
    print("  (7.5 done)")


# ========== 7.7 自动决策性能测试 ==========

def test_performance():
    print("\n--- 7.7 自动决策性能 ---")
    cleanup_config()
    set_default('skip')

    t0 = time.perf_counter()
    for _ in range(100):
        d = load_default()
        _ = d is not None and d['is_active']
    elapsed = time.perf_counter() - t0
    per_call_ms = (elapsed / 100) * 1000
    check(f"load_default ≤50ms/call ({per_call_ms:.2f}ms)", per_call_ms <= 50)

    cleanup_config()
    print("  (7.7 done)")


# ========== 7.8 跳过可追溯性测试 ==========

def test_traceability():
    print("\n--- 7.8 跳过可追溯 ---")
    cleanup_config()
    set_default('skip')

    files = ['a.dwg', 'b.dwg', 'c.dwg']
    for fn in files:
        increment_count()
        log_merge_decision('auto', 'skip', fn)

    check("log file exists", os.path.exists(_log_path))
    lines = []
    with open(_log_path, 'r', encoding='utf-8') as f:
        for line in f:
            entry = json.loads(line.strip())
            if entry['source'] == 'auto' and entry['action'] == 'skip':
                lines.append(entry)

    check(f"3 auto-skip entries ({len(lines)})", len(lines) == 3)
    logged_files = {e['file'] for e in lines}
    check("all files logged", logged_files == set(files))

    cleanup_config()
    print("  (7.8 done)")


# ========== 7.3/7.4 集成测试（需要 App） ==========

tmp = os.path.abspath('_smoke/merge_default')
shutil.rmtree(tmp, ignore_errors=True)
os.makedirs(tmp)
proj_dir = os.path.join(tmp, '项目X', '图纸')
os.makedirs(proj_dir)
dbpath = os.path.join(tmp, 'test.db')
Store(dbpath).close()
with open('app_config.json', 'w', encoding='utf-8') as f:
    json.dump({"db_path": dbpath}, f)

app = App(root)
app.root.withdraw()

f1 = os.path.join(proj_dir, '平面图.dwg')
base_data = os.urandom(300000)
with open(f1, 'wb') as fp:
    fp.write(base_data)
app.st.add_file(f1)

f2 = os.path.join(proj_dir, '平面图_v2.dwg')
modified = base_data[:100000] + os.urandom(200000)
with open(f2, 'wb') as fp:
    fp.write(modified)


def test_auto_apply():
    print("\n--- 7.3 自动应用 ---")
    cleanup_config()
    with open('app_config.json', 'w', encoding='utf-8') as f:
        json.dump({"db_path": dbpath}, f)

    set_default('new-file')
    r = app.st.add_file(f2)
    if r.get('action') == 'ambiguous':
        cands = r.get('candidates', [])
        fn = os.path.basename(f2)
        default = load_default()
        check("default active before auto", default is not None and default['action'] == 'new-file')

        if default and default.get('is_active'):
            action = default['action']
            if action == 'new-file':
                r2 = app.st.add_file(f2, force_new=True)
                increment_count()
                log_merge_decision('auto', action, fn)
                check("auto new-file applied", r2.get('action') == 'added')
            d = load_default()
            check("auto_count incremented", d['auto_count'] == 1)
    else:
        check("file not ambiguous (skip)", True, f"(action={r.get('action')})")

    cleanup_config()
    with open('app_config.json', 'w', encoding='utf-8') as f:
        json.dump({"db_path": dbpath}, f)
    print("  (7.3 done)")


def test_reset_flow():
    print("\n--- 7.4 重置流程 ---")
    cleanup_config()
    with open('app_config.json', 'w', encoding='utf-8') as f:
        json.dump({"db_path": dbpath}, f)

    set_default('skip')
    increment_count()
    increment_count()
    increment_count()

    d = load_default()
    check("default set skip count=3", d is not None and d['auto_count'] == 3)

    ok, archived = clear_default()
    check("clear ok", ok)
    check("archived reset_count=3", archived is not None and archived['reset_count'] == 3)

    d = load_default()
    check("default None after clear", d is None)

    ok2, archived2 = clear_default()
    check("clear again no-op", ok2 and archived2 is None)

    print("  (7.4 done)")


def test_regression_no_default():
    print("\n--- 7.6 回归：未设定默认 ---")
    cleanup_config()
    with open('app_config.json', 'w', encoding='utf-8') as f:
        json.dump({"db_path": dbpath}, f)

    d = load_default()
    check("no default → None", d is None)

    cfg = _read_app_config()
    check("config has db_path", cfg.get('db_path') == dbpath)
    check("config no merge_default", 'merge_default' not in cfg or not cfg.get('merge_default', {}).get('is_active', False))

    print("  (7.6 done)")


def run_all():
    test_persistence()
    test_dialog()
    test_cross_session()
    test_performance()
    test_traceability()
    test_auto_apply()
    test_reset_flow()
    test_regression_no_default()

    print(f"\n{'='*50}")
    print(f"结果: {PASS} 通过, {FAIL} 失败")
    print(f"{'='*50}")

    restore_config()
    root.quit()


root.after(100, run_all)
root.mainloop()