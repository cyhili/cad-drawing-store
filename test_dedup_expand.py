# -*- coding: utf-8 -*-
"""测试查重/合并窗口的树节点展开"""
import os, sys, tempfile, shutil, time
import tkinter as tk
from tkinter import ttk

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

def run_test():
    results = []
    def ok(msg): results.append(("OK", msg))
    def fail(msg): results.append(("FAIL", msg))
    
    tmpdir = tempfile.mkdtemp(prefix="test_dedup_")
    dbpath = os.path.join(tmpdir, "test.db")
    try:
        from cad_core import Store
        st = Store(dbpath)
        
        for i in range(3):
            f = os.path.join(tmpdir, f"test{i}.dwg")
            with open(f, 'wb') as fh:
                fh.write(b'\x41' * 10000)
            st.add_file(f)
        
        root = tk.Tk()
        try:
            from tkinterdnd2 import TkinterDnD
            root.destroy()
            root = TkinterDnD.Tk()
        except Exception:
            pass
        root.withdraw()
        
        tree = ttk.Treeview(root, columns=("name",), show="tree headings", selectmode="none")
        tree.pack()
        root.update()
        
        pnode = tree.insert("", tk.END, text="📁 group1 (3个文件)")
        child1 = tree.insert(pnode, tk.END, text="☑ file1")
        child2 = tree.insert(pnode, tk.END, text="☑ file2")
        child3 = tree.insert(pnode, tk.END, text="☑ file3")
        root.update()
        
        is_open = tree.item(pnode, "open")
        ok(f"父节点默认open状态: {is_open}")
        
        tree.item(pnode, open=False)
        root.update()
        is_open_after = tree.item(pnode, "open")
        ok(f"设置open=False后: {is_open_after}")
        
        children_visible = tree.get_children(pnode)
        ok(f"子节点数(始终可获取): {len(children_visible)}")
        
        tree.item(pnode, open=True)
        root.update()
        is_open_final = tree.item(pnode, "open")
        ok(f"设置open=True后: {is_open_final}")
        
        def on_click(e):
            item = tree.identify_row(e.y)
            if not item:
                return
            text = tree.item(item, "text")
            if text.startswith("☑ "):
                tree.item(item, text="☐ " + text[2:])
            elif text.startswith("☐ "):
                tree.item(item, text="☑ " + text[2:])
        
        tree.bind("<Button-1>", on_click)
        
        tree.item(pnode, open=False)
        root.update()
        
        indicator = tree.identify("element", 5, 10)
        ok(f"identify element at (5,10): {indicator}")
        
        tree.bind("<Button-1>", on_click, add="+")
        
        tree.item(pnode, open=False)
        root.update()
        ok("用add='+'绑定后测试展开")
        
        tree.item(pnode, open=True)
        root.update()
        is_open_plus = tree.item(pnode, "open")
        ok(f"add='+'绑定后open=True: {is_open_plus}")
        
        root.destroy()
        
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    
    return results


if __name__ == '__main__':
    print("=" * 60)
    print("查重/合并窗口树节点展开测试")
    print("=" * 60)
    
    results = run_test()
    passed = sum(1 for r in results if r[0] == "OK")
    failed = sum(1 for r in results if r[0] == "FAIL")
    
    for status, msg in results:
        prefix = "  [OK]" if status == "OK" else "  [FAIL]"
        print(f"{prefix} {msg}")
    
    print()
    print("=" * 60)
    print(f"结果: {passed} 通过, {failed} 失败")
    print("=" * 60)