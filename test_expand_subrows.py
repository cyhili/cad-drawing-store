# -*- coding: utf-8 -*-
"""验证版本子行展开/收起功能"""
import os, sys, tempfile, shutil, time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import tkinter as tk
from tkinter import ttk

def run_test():
    results = []
    def ok(msg): results.append(("OK", msg))
    def fail(msg): results.append(("FAIL", msg))
    
    tmpdir = tempfile.mkdtemp(prefix="test_expand_")
    dbpath = os.path.join(tmpdir, "test.db")
    try:
        from cad_core import Store
        st = Store(dbpath)
        
        f1 = os.path.join(tmpdir, "test1.dwg")
        with open(f1, 'wb') as f:
            f.write(b'\x41' * 10000)
        st.add_file(f1)
        
        with open(f1, 'wb') as f:
            f.write(b'\x42' * 10000)
        st.add_file(f1)
        
        with open(f1, 'wb') as f:
            f.write(b'\x43' * 10000)
        st.add_file(f1)
        
        rows, total, total_pages, page = st.list_files()
        ok(f"文件数={total}")
        
        fid = rows[0][0]
        versions = st.file_versions(fid)
        ok(f"版本数={len(versions)}")
        
        if len(versions) < 2:
            fail("需要至少2个版本才能测试展开")
            return results
        
        root = tk.Tk()
        root.withdraw()
        
        try:
            from tkinterdnd2 import TkinterDnD
            root.destroy()
            root = TkinterDnD.Tk()
            root.withdraw()
        except Exception:
            pass
        
        try:
            import CAD图纸存储器v2 as mainmod
        except Exception:
            root.destroy()
            fail("无法导入主模块")
            return results
        
        try:
            app = mainmod.App(root)
        except Exception as e:
            import traceback
            traceback.print_exc()
            root.destroy()
            fail(f"App初始化失败: {e}")
            return results
        
        try:
            app.dbpath = dbpath
            app.open_db()
            ok(f"app.st is None: {app.st is None}")
            if app.st:
                rows_check, total_check, _, _ = app.st.list_files()
                ok(f"数据库查询: {total_check} 文件, {len(rows_check)} 行")
            
            rows_data, total_data, tp_data, pg_data = app.st.list_files()
            stats_data = app.st.stats()
            app._fill_table(rows_data, total_data, stats_data, None, tp_data, pg_data, None)
            root.update()
        except Exception as e:
            fail(f"open_db异常: {e}")
            import traceback
            traceback.print_exc()
        
        for _ in range(10):
            root.update()
            time.sleep(0.2)
            root.update()
        
        tbl = app.tbl
        children = tbl.get_children("")
        ok(f"表格行数={len(children)}")
        
        if not children:
            fail("表格无行，无法测试")
            root.destroy()
            return results
        
        file_iid = None
        for iid in children:
            did = tbl.set(iid, "id")
            if did and not did.startswith("__DIR__") and not did.startswith("__SUB__"):
                file_iid = iid
                break
        
        if not file_iid:
            fail("未找到文件行")
            root.destroy()
            return results
        ok(f"找到文件行: {tbl.set(file_iid, 'id')}")
        
        ver_text = tbl.set(file_iid, "ver")
        ok(f"版本列文本='{ver_text}'")
        
        has_arrow = "▶" in ver_text or "▼" in ver_text
        if has_arrow:
            ok("版本列含展开箭头")
        else:
            fail(f"版本列无展开箭头: '{ver_text}'")
        
        mgr = app.mgr
        is_exp_before = mgr.is_expanded(file_iid)
        ok(f"展开前 is_expanded={is_exp_before}")
        
        cols = tbl["columns"]
        ver_idx = cols.index("ver") + 1
        ok(f"ver列索引=#{ver_idx}")
        
        bbox = tbl.bbox(file_iid)
        if bbox:
            ok(f"行bbox={bbox}")
            x, y, w, h = bbox
            
            col_x = 0
            for i, c in enumerate(cols):
                col_w = tbl.column(c, "width")
                if i + 1 == ver_idx:
                    col_x = x + col_w // 2
                    break
                x += col_w
            
            ok(f"计算ver列中心x={col_x}")
            
            tbl.event_generate("<Button-1>", x=col_x, y=y + h // 2)
            root.update()
            time.sleep(0.1)
            root.update()
            
            is_exp_after = mgr.is_expanded(file_iid)
            ok(f"点击后 is_expanded={is_exp_after}")
            
            if is_exp_after:
                ok("✅ 子行展开成功")
                sub_children = tbl.get_children(file_iid)
                ok(f"子行数={len(sub_children)}")
                
                all_children = tbl.get_children("")
                ok(f"展开后总行数={len(all_children)}")
            else:
                fail("❌ 子行未展开")
            
            tbl.event_generate("<Button-1>", x=col_x, y=y + h // 2)
            root.update()
            time.sleep(0.1)
            root.update()
            
            is_exp_final = mgr.is_expanded(file_iid)
            if not is_exp_final:
                ok("✅ 再次点击收起成功")
            else:
                fail("❌ 再次点击未收起")
        else:
            ok("行bbox为空（窗口未映射），直接调用toggle测试")
            mgr.toggle(file_iid, "ver", 0)
            root.update()
            
            is_exp_after = mgr.is_expanded(file_iid)
            ok(f"toggle后 is_expanded={is_exp_after}")
            
            if is_exp_after:
                ok("✅ 子行展开成功")
                sub_children = tbl.get_children(file_iid)
                ok(f"子行数={len(sub_children)}")
                
                for sc in sub_children:
                    sub_vals = tbl.set(sc, "id")
                    sub_name = tbl.set(sc, "filename")
                    ok(f"  子行: id={sub_vals} name={sub_name}")
            else:
                fail("❌ 子行未展开")
            
            mgr.toggle(file_iid, "ver", 0)
            root.update()
            
            is_exp_final = mgr.is_expanded(file_iid)
            if not is_exp_final:
                ok("✅ 再次toggle收起成功")
            else:
                fail("❌ 再次toggle未收起")
        
        ver_text_after = tbl.set(file_iid, "ver")
        ok(f"最终版本列文本='{ver_text_after}'")
        
        root.destroy()
        
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    
    return results


if __name__ == '__main__':
    print("=" * 60)
    print("版本子行展开/收起测试")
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
    
    sys.exit(0 if failed == 0 else 1)