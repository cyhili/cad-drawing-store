# -*- coding: utf-8 -*-
"""测量完整App启动耗时"""
import os, sys, time, tempfile, shutil

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import tkinter as tk

DB_PATH = r"D:\tools\CAD\CAD图纸库.db"

tmpdir = tempfile.mkdtemp(prefix="test_startup_")
cfg_path = os.path.join(BASE, "app_config.json")
cfg_backup = None
if os.path.exists(cfg_path):
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg_backup = f.read()

import json
cfg = {"db_path": DB_PATH}
with open(cfg_path, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, ensure_ascii=False)

try:
    from tkinterdnd2 import TkinterDnD
    root = TkinterDnD.Tk()
except Exception:
    root = tk.Tk()
root.withdraw()

root.option_add("*font", ("Microsoft YaHei", 9))

t0 = time.time()
import CAD图纸存储器v2 as mainmod
t_import = time.time() - t0
print(f"导入模块: {t_import:.3f}s")

t0 = time.time()
app = mainmod.App(root)
t_init = time.time() - t0
print(f"App.__init__: {t_init:.3f}s")

root.update()
t0 = time.time()
root.update()
t_update = time.time() - t0
print(f"root.update(): {t_update:.3f}s")

time.sleep(0.5)
root.update()
time.sleep(0.5)
root.update()

tbl = app.tbl
children = tbl.get_children("")
print(f"表格行数: {len(children)}")

if app.st:
    t0 = time.time()
    s = app.st.stats()
    t_stats = time.time() - t0
    print(f"stats(): {t_stats:.3f}s (文件={s['files']}, 版本={s['versions']})")

    t0 = time.time()
    rows, total, tp, pg = app.st.list_files()
    t_list = time.time() - t0
    print(f"list_files(): {t_list:.3f}s (total={total})")

print(f"\n总启动耗时(导入+init): {t_import + t_init:.3f}s")

root.destroy()

if cfg_backup is not None:
    with open(cfg_path, 'w', encoding='utf-8') as f:
        f.write(cfg_backup)
else:
    os.remove(cfg_path)
shutil.rmtree(tmpdir, ignore_errors=True)