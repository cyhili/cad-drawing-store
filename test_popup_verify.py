# -*- coding: utf-8 -*-
"""弹窗尺寸与控件可见性程序化验证"""
import os, sys, json, shutil
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

_cfg_path = os.path.join(BASE, 'app_config.json')
_cfg_bak = None
if os.path.exists(_cfg_path):
    with open(_cfg_path, 'r', encoding='utf-8') as _f:
        _cfg_bak = _f.read()

import tkinter as tk
from tkinter import ttk
try:
    from tkinterdnd2 import TkinterDnD
    root = TkinterDnD.Tk()
except Exception:
    root = tk.Tk()

import CAD图纸存储器v2 as v2mod
from CAD图纸存储器v2 import (App, MergeConfirmDialog, VersionPickerPopup,
                              PANEL_WIDTH, PANEL_MAX_HEIGHT, PANEL_ROW_HEIGHT)
from cad_core import Store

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

def collect_all_widgets(widget):
    result = [widget]
    for child in widget.winfo_children():
        result.extend(collect_all_widgets(child))
    return result

tmp = os.path.abspath('_smoke/popup_verify')
shutil.rmtree(tmp, ignore_errors=True)
os.makedirs(tmp)
proj_dir = os.path.join(tmp, '项目V', '图纸')
os.makedirs(proj_dir)
dbpath = os.path.join(tmp, 'verify.db')
Store(dbpath).close()
with open('app_config.json', 'w', encoding='utf-8') as f:
    json.dump({"db_path": dbpath}, f)

app = App(root)
app.root.withdraw()

f1 = os.path.join(proj_dir, '设计图.dwg')
base_data = os.urandom(300000)
with open(f1, 'wb') as fp:
    fp.write(base_data)
app.st.add_file(f1)

f2 = os.path.join(proj_dir, '设计图v2.dwg')
mod_data = base_data[:100000] + os.urandom(200000)
with open(f2, 'wb') as fp:
    fp.write(mod_data)
app.st.add_file(f2)

f3 = os.path.join(proj_dir, '设计图v3.dwg')
mod_data2 = base_data[:50000] + os.urandom(250000)
with open(f3, 'wb') as fp:
    fp.write(mod_data2)
app.st.add_file(f3)

app._refresh_table_async()
root.update()

def verify_picker():
    print("\n=== VersionPickerPopup 验证 ===")
    iid = None
    for item in app.tbl.get_children():
        ver_text = app.tbl.set(item, "ver")
        if "版" in ver_text:
            iid = item
            break
    check("找到多版本行", iid is not None)

    if iid:
        fid = app._fid_of(iid)
        f = app.st.find_file(fid)
        versions = app.st.file_versions(fid)
        cur_vno = app.st._latest_version(fid)[1]
        picker_versions = [(v[1], v[2], v[8], v[6], v[1] == cur_vno) for v in versions]

        popup = VersionPickerPopup(app.root, fid, f[1], picker_versions,
                                   on_action=lambda a, v: None)
        popup.update_idletasks()
        root.update()

        w = popup.winfo_reqwidth()
        h = popup.winfo_reqheight()
        check(f"req宽度={w} (>={PANEL_WIDTH})", w >= PANEL_WIDTH, f"(w={w})")
        check(f"req高度={h} (>=300)", h >= 300, f"(h={h})")

        tree_items = popup.tree.get_children()
        check(f"版本列表有{len(tree_items)}行", len(tree_items) == 3, f"({len(tree_items)}行)")

        all_w = collect_all_widgets(popup)
        buttons = [w for w in all_w if isinstance(w, ttk.Button)]
        check(f"按钮数={len(buttons)} (期望4)", len(buttons) >= 4, f"({len(buttons)}个)")

        btn_texts = [b.cget("text") for b in buttons]
        check("有'▶ 打开'", any("打开" in t for t in btn_texts), f"({btn_texts})")
        check("有'📤 导出'", any("导出" in t for t in btn_texts), f"({btn_texts})")
        check("有'⏪ 回滚'", any("回滚" in t for t in btn_texts), f"({btn_texts})")
        check("有'✕ 关闭'", any("关闭" in t for t in btn_texts), f"({btn_texts})")

        for b in buttons:
            bw = b.winfo_reqwidth()
            bh = b.winfo_reqheight()
            check(f"按钮'{b.cget('text')}'有尺寸", bw > 1 and bh > 1, f"(size={bw}x{bh})")

        popup.destroy()
        root.update()

def verify_merge_dialog():
    print("\n=== MergeConfirmDialog 验证 ===")
    app.root.deiconify()
    candidates = [("fid1", "已有文件.dwg", "名称相似")]
    dlg = MergeConfirmDialog(app.root, "新文件.dwg", candidates, multi=False)
    dlg.update_idletasks()
    root.update()

    w = dlg.winfo_width()
    h = dlg.winfo_height()
    check(f"实际宽度={w} (>=460)", w >= 460, f"(w={w})")
    check(f"实际高度={h} (>=260)", h >= 260, f"(h={h})")

    all_w = collect_all_widgets(dlg)
    buttons = [w for w in all_w if isinstance(w, ttk.Button)]
    check(f"按钮数={len(buttons)} (期望3)", len(buttons) == 3, f"({len(buttons)}个)")

    btn_texts = [b.cget("text") for b in buttons]
    check("有'合并为新版本'", "合并为新版本" in btn_texts, f"({btn_texts})")
    check("有'作为新文件'", "作为新文件" in btn_texts, f"({btn_texts})")
    check("有'跳过'", "跳过" in btn_texts, f"({btn_texts})")

    checkboxes = [w for w in all_w if isinstance(w, ttk.Checkbutton)]
    check(f"复选框数={len(checkboxes)} (期望1)", len(checkboxes) == 1, f"({len(checkboxes)}个)")

    for b in buttons:
        bw = b.winfo_reqwidth()
        bh = b.winfo_reqheight()
        check(f"按钮'{b.cget('text')}'有尺寸", bw > 1 and bh > 1, f"(size={bw}x{bh})")

    dlg.destroy()
    root.update()

    dlg2 = MergeConfirmDialog(app.root, "新文件.dwg",
                              [("fid1", "a.dwg"), ("fid2", "b.dwg")], multi=True)
    dlg2.update_idletasks()
    root.update()
    w2 = dlg2.winfo_width()
    h2 = dlg2.winfo_height()
    check(f"多候选实际宽度={w2} (>=460)", w2 >= 460, f"(w={w2})")
    check(f"多候选实际高度={h2} (>=260)", h2 >= 260, f"(h={h2})")
    dlg2.destroy()
    app.root.withdraw()
    root.update()
    dlg2.destroy()
    root.update()

def run_all():
    verify_picker()
    verify_merge_dialog()

    print(f"\n{'='*50}")
    print(f"结果: {PASS} 通过, {FAIL} 失败")
    print(f"{'='*50}")

    if _cfg_bak is not None:
        with open(_cfg_path, 'w', encoding='utf-8') as f:
            f.write(_cfg_bak)
    else:
        try:
            os.remove(_cfg_path)
        except Exception:
            pass
    root.quit()

root.after(200, run_all)
root.mainloop()