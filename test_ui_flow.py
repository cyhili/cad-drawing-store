# -*- coding: utf-8 -*-
"""UI 层集成测试：在 mainloop 中通过 after 驱动各功能路径"""
import os, sys, json, time, shutil, random
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

# 备份可能已存在的 app_config.json，测试结束后还原，避免污染真实配置
_cfg_path = os.path.join(BASE, 'app_config.json')
_cfg_bak = None
if os.path.exists(_cfg_path):
    with open(_cfg_path, 'r', encoding='utf-8') as _f:
        _cfg_bak = _f.read()

import tkinter as tk
try:
    from tkinterdnd2 import TkinterDnD
    root = TkinterDnD.Tk()
except Exception:
    root = tk.Tk()
import CAD图纸存储器v2 as v2mod
from CAD图纸存储器v2 import App
from cad_core import Store, md5_of


class AutoMB:
    """无头环境自动应答所有模态对话框"""
    def askyesno(self, *a, **k):
        print('   [auto-dialog] askyesno → 是')
        return True

    def askyesnocancel(self, *a, **k):
        return True

    def showinfo(self, *a, **k):
        return True

    def showwarning(self, *a, **k):
        return True

    def showerror(self, *a, **k):
        return True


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

def wait_do(sec, fn):
    """等待 sec 秒后执行 fn（在 mainloop 中）"""
    root.after(int(sec * 1000), fn)

tmp = os.path.abspath('_smoke/ui')
shutil.rmtree(tmp, ignore_errors=True)
os.makedirs(tmp)
disk_root = os.path.join(tmp, '图纸库')
proj_dir = os.path.join(disk_root, '项目A', '图纸')
os.makedirs(proj_dir)
dbpath = os.path.join(tmp, 'ui.db')
Store(dbpath).close()  # 预创建，避免 get_default_db 回退
with open('app_config.json', 'w', encoding='utf-8') as f:
    json.dump({"db_path": dbpath}, f)

app = App(root)
app.root.withdraw()

f1 = os.path.join(proj_dir, '平面图.dwg')
base = os.urandom(400000)
with open(f1, 'wb') as fp:
    fp.write(base)
r = app.st.add_file(f1)
f2 = os.path.join(proj_dir, '平面图v2.dwg')
with open(f2, 'wb') as fp:
    fp.write(base + b'EDIT1')
r2 = app.st.add_file(f2)
fid = r2['file_id']

def t1():
    print("== 1. 入库识别 ==")
    check("首次入库", r['action'] == 'new-file', r['identified'])
    check("改名+修改→新版本(增量)", r2['action'] == 'new-version' and r2['kind'] == 'delta',
          f"{r2['identified']} v{r2['version_no']}")
    wait_do(0.3, t2)

def t2():
    print("== 2. 列表刷新/筛选 ==")
    app._refresh_table_async()
    wait_do(2, t2b)

def t2b():
    rows = app.tbl.get_children()
    check("表格有数据", len(rows) == 1, f"{len(rows)}行")
    if not rows:
        return finish()
    vals = app.tbl.item(rows[0], "values")
    check("显示版本数", vals[6] == '▶ 2版', f"版本列={vals[6]}")
    check("显示增量标记", vals[5] == '增量', f"方式列={vals[5]}")
    check("_id_map 反查", app._fid_of(rows[0]) == fid)
    app.var_search.set('立面')
    wait_do(1.5, t2c)

def t2c():
    check("搜索无匹配时表格空", len(app.tbl.get_children()) == 0)
    app.var_search.set('平面')
    wait_do(1.5, t2d)

def t2d():
    check("搜索有匹配", len(app.tbl.get_children()) == 1)
    app.var_search.set('')
    wait_do(1, t3)

def t3():
    print("== 3. 版本历史窗口 ==")
    iid = app.tbl.get_children()[0]
    app.show_version_history(iid)
    wait_do(1, t3b)

def t3b():
    wins = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
    check("版本历史窗口打开", len(wins) >= 1)
    for w in wins:
        w.destroy()
    wait_do(0.3, t4)

def t4():
    print("== 4. 编辑回库 ==")
    tmppath = os.path.join(tmp, 'opened', '平面图v2.dwg')
    os.makedirs(os.path.dirname(tmppath), exist_ok=True)
    with open(tmppath, 'wb') as fp:
        fp.write(base + b'EDIT1' + b'EDIT2')
    app.opened_files[tmppath] = (fid, time.time() - 100, '平面图v2.dwg', False)
    app._save_sync_config({"root_dir": disk_root, "sync_dir": disk_root})
    app.update_back_to_db()
    wait_do(2, t4b)

def t4b():
    vs = app.st.file_versions(fid)
    check("回库生成v3", len(vs) == 3, f"{len(vs)}版")
    check("v3为增量", vs[2][6] == 'delta', vs[2][6])
    check("磁盘同步写出", os.path.exists(os.path.join(proj_dir, '平面图v2.dwg')))
    with open(os.path.join(proj_dir, '平面图v2.dwg'), 'rb') as fp:
        check("磁盘内容=库最新", md5_of(fp.read()) == vs[2][3])
    wait_do(0.3, t5)

def t5():
    print("== 5. 回滚 ==")
    r = app.st.rollback(fid, 1)
    check("回滚生成v4", r['version_no'] == 4 and app.st.export(fid) == base)
    wait_do(0.3, t6)

def t6():
    print("== 6. 查重窗口 ==")
    proj_b = os.path.join(disk_root, '项目B')
    os.makedirs(proj_b, exist_ok=True)
    f3 = os.path.join(proj_b, '标准件.dwg')
    with open(f3, 'wb') as fp:
        fp.write(base)
    app.st.add_file(f3)
    app.dedup_analysis()
    wait_do(2, t6b)

def t6b():
    wins = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
    check("查重窗口打开", len(wins) >= 1)
    for w in wins:
        w.destroy()
    wait_do(0.3, t7)

def t7():
    print("== 7. 目录同步(磁盘→库) ==")
    proj = app.st.current_project(fid)
    with open(f1, 'wb') as fp:
        fp.write(base + b'DISKEDIT')
    r = app.st.add_file(f1, project=proj)
    check("磁盘修改→新版本", r['action'] == 'new-version', f"v{r['version_no']}")
    f4 = os.path.join(proj_dir, '立面图.dwg')
    with open(f4, 'wb') as fp:
        fp.write(os.urandom(100000))
    r = app.st.add_file(f4, project=proj)
    check("磁盘新文件→入库", r['action'] == 'new-file')
    globals()['f4'] = f4
    wait_do(0.3, t8)

def t8():
    print("== 8. 同步到磁盘 ==")
    app.sync_dir_to_disk(None, proj_override=app.st.current_project(fid))
    wait_do(2, t8b)

def t8b():
    check("立面图已写盘", os.path.exists(globals().get('f4', '')))
    wait_do(0.3, t9)

def t9():
    print("== 9. 删除/回收站/恢复 ==")
    app._refresh_table_async()
    wait_do(2, t9b)

def t9b():
    items = app.tbl.get_children()
    if items:
        app.tbl.selection_set(items[0])
        app.delete_selected()
    wait_do(1, t9c)

def t9c():
    rows, total, _, _ = app.st.list_files()
    check("软删除生效", total == 2, f"剩{total}")
    check("回收站有记录", len(app.st.deleted_list()) >= 1)
    for fid2, fn, proj, size, t in app.st.deleted_list():
        app.st.restore_file(fid2)
    rows, total, _, _ = app.st.list_files()
    check("恢复后列表完整", total == 3, f"{total}个文件")
    wait_do(0.3, t10)

def t10():
    print("== 10. 导出 ==")
    outdir = os.path.join(tmp, 'export')
    os.makedirs(outdir, exist_ok=True)
    out1 = os.path.join(outdir, '平面图v2.dwg')
    raw_w = app.st.export(fid, None, out1)
    with open(out1, 'rb') as fp:
        disk = fp.read()
    raw_m = app.st.export(fid)
    print(f"   [debug] 写盘{len(disk)}B 内存{len(raw_m)}B 写返回值{len(raw_w)}B "
          f"md5盘={md5_of(disk)[:8]} md5存={md5_of(raw_m)[:8]}")
    check("导出当前版本", md5_of(disk) == md5_of(raw_m))
    out2 = os.path.join(outdir, 'v1.dwg')
    app.st.export(fid, 1, out2)
    check("导出历史版本", os.path.getsize(out2) == 400000)
    wait_do(0.3, t11)

def t11():
    print("== 11. VACUUM ==")
    app.vacuum_db()
    wait_do(4, t11b)

def t11b():
    check("VACUUM后库可开", app.st is not None and app.st.conn is not None)
    s = app.st.stats()
    check("统计字段完整", s['files'] == 3 and s['versions'] >= 6,
          f"{s['files']}文件/{s['versions']}版本/增量{s['kind_counts']}")
    print(f"     逻辑 {s['logical_size']}B → 存储 {s['stored_size']}B, 去重省 {s['dedup_saved']}B, 增量省 {s['delta_saved']}B")
    finish()

def finish():
    global PASS, FAIL
    try:
        app.st.close()
    except Exception:
        pass
    # 清理测试痕迹：还原 app_config.json、删除临时目录
    try:
        if _cfg_bak is None:
            if os.path.exists(_cfg_path):
                os.remove(_cfg_path)
        else:
            with open(_cfg_path, 'w', encoding='utf-8') as _f:
                _f.write(_cfg_bak)
    except Exception:
        pass
    shutil.rmtree(os.path.abspath('_smoke'), ignore_errors=True)
    root.after(200, root.destroy)
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)

root.after(300, t1)
root.mainloop()
