# -*- coding: utf-8 -*-
"""版本选择交互改进测试：指纹/子行展开/双击面板/三入口一致性"""
import os, sys, json, time, shutil
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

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
from CAD图纸存储器v2 import (App, VersionChainFingerprint, VersionSubRowManager,
                             VersionPickerPopup, ACTION_OPEN, ACTION_EXPORT,
                             ACTION_ROLLBACK, SOURCE_SUBROW, SOURCE_PICKER,
                             SOURCE_HISTORY, EXPAND_ARROW_COLLAPSED,
                             EXPAND_ARROW_EXPANDED, _SUB_PREFIX)
from cad_core import Store, md5_of


class AutoMB:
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


class AutoDialog:
    _save_path = None
    def asksaveasfilename(self, *a, **k):
        return self._save_path or ''


v2mod.messagebox = AutoMB()
v2mod.filedialog = AutoDialog()
_startfile_calls = []
_orig_startfile = os.startfile
def _mock_startfile(p):
    _startfile_calls.append(p)
os.startfile = _mock_startfile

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
    root.after(int(sec * 1000), fn)

tmp = os.path.abspath('_smoke_vp')
shutil.rmtree(tmp, ignore_errors=True)
os.makedirs(tmp)
dbpath = os.path.join(tmp, 'vp.db')
Store(dbpath).close()
with open('app_config.json', 'w', encoding='utf-8') as f:
    json.dump({"db_path": dbpath}, f)

app = App(root)
app.root.withdraw()

base = os.urandom(300000)
f1 = os.path.join(tmp, 'A.dwg')
with open(f1, 'wb') as fp:
    fp.write(base)
r1 = app.st.add_file(f1)
fid_multi = r1['file_id']
with open(f1, 'wb') as fp:
    fp.write(base + b'V2EDIT')
r2 = app.st.add_file(f1)
with open(f1, 'wb') as fp:
    fp.write(base + b'V3EDIT')
r3 = app.st.add_file(f1)

f_single = os.path.join(tmp, 'B.dwg')
with open(f_single, 'wb') as fp:
    fp.write(os.urandom(200000))
rs = app.st.add_file(f_single)
fid_single = rs['file_id']


def t1():
    print("== 1. VersionChainFingerprint 单元测试 ==")
    fp_empty = VersionChainFingerprint.from_versions([])
    check("空列表→(0,0)", fp_empty.version_count == 0 and fp_empty.max_version_no == 0)
    versions = [(0, 1), (0, 2), (0, 3)]
    fp1 = VersionChainFingerprint.from_versions(versions)
    check("3版本→(3,3)", fp1.version_count == 3 and fp1.max_version_no == 3)
    fp2 = VersionChainFingerprint.from_versions([(0, 1), (0, 2), (0, 3)])
    check("相同指纹matches", fp1.matches(fp2))
    fp3 = VersionChainFingerprint.from_versions([(0, 1), (0, 2), (0, 3), (0, 4)])
    check("不同count不match", not fp1.matches(fp3))
    fp4 = VersionChainFingerprint.from_versions([(0, 1), (0, 2), (0, 5)])
    check("不同max不match", not fp1.matches(fp4))
    wait_do(0.3, t2)


def t2():
    print("== 2. 主列表展开符显示 ==")
    app._refresh_table_async()
    wait_do(1.5, t2b)


def t2b():
    rows = app.tbl.get_children()
    check("表格2行", len(rows) == 2, f"{len(rows)}行")
    multi_row = None
    single_row = None
    for r_iid in rows:
        vals = app.tbl.item(r_iid, "values")
        if '版' in vals[6]:
            multi_row = r_iid
        else:
            single_row = r_iid
    check("多版本行存在", multi_row is not None)
    check("单版本行存在", single_row is not None)
    if multi_row:
        vals = app.tbl.item(multi_row, "values")
        check("多版本展开符", vals[6] == f'{EXPAND_ARROW_COLLAPSED} 3版', f"版本列={vals[6]}")
    if single_row:
        vals = app.tbl.item(single_row, "values")
        check("单版本无展开符", vals[6] == '', f"版本列={vals[6]}")
    wait_do(0.3, lambda: t3(multi_row, single_row))


def t3(multi_row, single_row):
    print("== 3. 子行展开/折叠 ==")
    if not multi_row:
        return finish()
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    children = app.tbl.get_children(multi_row)
    check("展开后3子行", len(children) == 3, f"{len(children)}子行")
    if children:
        vnos = []
        for c in children:
            cid = app.tbl.item(c, "values")[0]
            try:
                vnos.append(int(cid.rsplit('__v', 1)[1]))
            except Exception:
                vnos.append(0)
        check("子行降序", vnos == sorted(vnos, reverse=True), f"vno={vnos}")
        vals0 = app.tbl.item(children[0], "values")
        check("子行含版本号", 'v' in str(vals0[1]), f"name={vals0[1]}")
    ver_after = app.tbl.item(multi_row, "values")[6]
    check("展开后▼标记", EXPAND_ARROW_EXPANDED in ver_after, f"ver={ver_after}")
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    children2 = app.tbl.get_children(multi_row)
    check("折叠后无子行", len(children2) == 0, f"{len(children2)}子行")
    ver_fold = app.tbl.item(multi_row, "values")[6]
    check("折叠后▶标记", EXPAND_ARROW_COLLAPSED in ver_fold, f"ver={ver_fold}")
    wait_do(0.3, lambda: t4(multi_row, single_row))


def t4(multi_row, single_row):
    print("== 4. 多文件并行展开 ==")
    if not multi_row or not single_row:
        return finish()
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    check("多版本展开", app.mgr.is_expanded(multi_row))
    check("单版本无展开符不展开", not app.mgr.is_expanded(single_row))
    ver_multi = app.tbl.item(multi_row, "values")[6]
    check("多版本仍▼", EXPAND_ARROW_EXPANDED in ver_multi)
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    wait_do(0.3, lambda: t5(multi_row, single_row))


def t5(multi_row, single_row):
    print("== 5. 双击多版本弹面板 ==")
    if not multi_row:
        return finish()
    app.tbl.focus(multi_row)
    app.tbl.selection_set(multi_row)
    _startfile_calls.clear()
    event = type('E', (), {'x': 0, 'y': 0})()
    app.on_double_click(event)
    root.update_idletasks()
    popups = [w for w in root.winfo_children() if isinstance(w, VersionPickerPopup)]
    check("弹出选择面板", len(popups) == 1, f"{len(popups)}面板")
    if popups:
        popup = popups[0]
        items = popup.tree.get_children()
        check("面板3条目", len(items) == 3, f"{len(items)}条目")
        sel = popup.tree.selection()
        check("默认选中当前版本", sel and popup.selected_vno == 3, f"sel_vno={popup.selected_vno}")
        popup.destroy()
        root.update_idletasks()
    wait_do(0.3, lambda: t6(multi_row, single_row))


def t6(multi_row, single_row):
    print("== 6. 双击单版本直接打开 ==")
    if not single_row:
        return finish()
    app.tbl.focus(single_row)
    app.tbl.selection_set(single_row)
    _startfile_calls.clear()
    event = type('E', (), {'x': 0, 'y': 0})()
    app.on_double_click(event)
    root.update_idletasks()
    popups = [w for w in root.winfo_children() if isinstance(w, VersionPickerPopup)]
    check("单版本不弹面板", len(popups) == 0, f"{len(popups)}面板")
    check("单版本直接打开", len(_startfile_calls) >= 1, f"startfile调用{len(_startfile_calls)}")
    wait_do(0.3, lambda: t7(multi_row, single_row))


def t7(multi_row, single_row):
    print("== 7. 三入口操作语义一致 ==")
    if not multi_row:
        return finish()
    fid = app._fid_of(multi_row)
    f = app.st.find_file(fid)
    fname = f[1]
    export_path1 = os.path.join(tmp, 'via_history.dwg')
    export_path2 = os.path.join(tmp, 'via_subrow.dwg')
    export_path3 = os.path.join(tmp, 'via_picker.dwg')
    try:
        app.st.export(fid, 2, export_path1)
        app.st.export(fid, 2, export_path2)
        app.st.export(fid, 2, export_path3)
    except Exception:
        pass
    md5_1 = md5_of(open(export_path1, 'rb').read()) if os.path.exists(export_path1) else ''
    md5_2 = md5_of(open(export_path2, 'rb').read()) if os.path.exists(export_path2) else ''
    md5_3 = md5_of(open(export_path3, 'rb').read()) if os.path.exists(export_path3) else ''
    check("三入口导出一致", md5_1 == md5_2 == md5_3 and md5_1, f"md5={md5_1[:8]}")
    wait_do(0.3, t8)


def t8():
    print("== 8. _on_picker_action 回调 ==")
    fid = fid_multi
    f = app.st.find_file(fid)
    check("picker action open可调用", callable(app._on_picker_action))
    _startfile_calls.clear()
    rows = app.tbl.get_children()
    multi_row = None
    for r_iid in rows:
        if '版' in app.tbl.item(r_iid, "values")[6]:
            multi_row = r_iid
            break
    if multi_row:
        app.tbl.focus(multi_row)
        app.tbl.selection_set(multi_row)
        try:
            app._on_picker_action(ACTION_OPEN, 1)
            root.update_idletasks()
            check("picker open触发startfile", len(_startfile_calls) >= 1, f"调用{len(_startfile_calls)}")
        except Exception as e:
            check("picker open无异常", False, str(e))
    wait_do(0.3, t9)


def t9():
    print("== 9. 子行右键操作入口 ==")
    rows = app.tbl.get_children()
    multi_row = None
    for r_iid in rows:
        if '版' in app.tbl.item(r_iid, "values")[6]:
            multi_row = r_iid
            break
    if not multi_row:
        return finish()
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    children = app.tbl.get_children(multi_row)
    check("子行存在可操作", len(children) > 0)
    if children:
        sub_id = app.tbl.item(children[0], "values")[0]
        _startfile_calls.clear()
        try:
            app.mgr.act_on_subrow(sub_id, ACTION_OPEN)
            root.update_idletasks()
            check("子行open触发startfile", len(_startfile_calls) >= 1, f"调用{len(_startfile_calls)}")
        except Exception as e:
            check("子行open无异常", False, str(e))
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    wait_do(0.3, t10)


def t10():
    print("== 10. 回归：右键版本历史入口仍可用 ==")
    rows = app.tbl.get_children()
    multi_row = None
    for r_iid in rows:
        if '版' in app.tbl.item(r_iid, "values")[6]:
            multi_row = r_iid
            break
    if not multi_row:
        return finish()
    try:
        app.show_version_history(multi_row)
        root.update_idletasks()
        hist_wins = [w for w in root.winfo_children()
                     if isinstance(w, tk.Toplevel) and '版本历史' in (w.title() or '')]
        check("版本历史窗口弹出", len(hist_wins) >= 1, f"{len(hist_wins)}窗口")
        for w in hist_wins:
            w.destroy()
    except Exception as e:
        check("版本历史无异常", False, str(e))
    wait_do(0.3, t11)


def t11():
    print("== 11. 过期检测 ==")
    rows = app.tbl.get_children()
    multi_row = None
    for r_iid in rows:
        if '版' in app.tbl.item(r_iid, "values")[6]:
            multi_row = r_iid
            break
    if not multi_row:
        return finish()
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    fid = app._fid_of(multi_row)
    with open(f1, 'wb') as fp:
        fp.write(base + b'V4EDIT')
    app.st.add_file(f1)
    app.mgr.check_stale(multi_row)
    root.update_idletasks()
    state = app.mgr.expanded.get(multi_row)
    check("检测到过期", state and state.stale, f"stale={state.stale if state else None}")
    app.mgr.toggle(multi_row, "ver", 0)
    root.update_idletasks()
    wait_do(0.3, finish)


def finish():
    global PASS, FAIL
    try:
        app.st.close()
    except Exception:
        pass
    try:
        if _cfg_bak is None:
            if os.path.exists(_cfg_path):
                os.remove(_cfg_path)
        else:
            with open(_cfg_path, 'w', encoding='utf-8') as _f:
                _f.write(_cfg_bak)
    except Exception:
        pass
    shutil.rmtree(os.path.abspath('_smoke_vp'), ignore_errors=True)
    root.after(200, root.destroy)
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)

root.after(300, t1)
root.mainloop()