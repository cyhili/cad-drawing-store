# -*- coding: utf-8 -*-
"""
真实 DWG 端到端测试：D:/tools/CAD/v2/测试/ 下的「同图多批次」文件
================================================================
验证 V2 对真实工程图纸的两个核心目标：
  1. 文件单一性：批次号不同但标题相同的文件 → 识别为同一张图（版本链）
  2. 增量存储：修改只存差量 + 当时所用的名称

流程（对临时库，不碰任何真实数据库）：
  A. 全部确认合并  → 1 个逻辑文件 / 6 个版本 / 逐版本 MD5 校验
  B. 全部作为新文件 → 6 个独立文件 + 查重「相似命名」组可发现（补救通道）
"""
import os
import sys
import shutil
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from cad_core import Store, md5_of, fmt_size

SRC = os.path.join(BASE, '测试')


def load_files():
    fs = [f for f in os.listdir(SRC) if os.path.splitext(f)[1].lower() == '.dwg']
    return sorted(fs, key=lambda f: os.path.getmtime(os.path.join(SRC, f)))


def run(merge):
    """merge=True 模拟用户在确认弹窗点『是』；False 模拟点『否』(作为新文件)"""
    tmp = tempfile.mkdtemp(prefix='dwg_e2e_')
    db = os.path.join(tmp, 'e2e.db')
    st = Store(db)
    files = load_files()
    origin = {}          # 序号 -> 原始 MD5
    rows = []            # (序号, 动作, 识别依据, 版本号, 方式, 存储大小)
    try:
        for i, fn in enumerate(files, 1):
            p = os.path.join(SRC, fn)
            with open(p, 'rb') as fp:
                origin[i] = md5_of(fp.read())
            pick = (lambda c, _fn, _fp: c[0][0]) if merge else (lambda c, _fn, _fp: 'new')
            r = st.add_file(p, on_ambiguous=pick)
            rows.append((i, fn, r))

        print(f"\n{'=' * 72}")
        print(f"场景 {'A: 全部确认合并' if merge else 'B: 全部作为新文件'}")
        print('=' * 72)
        print(f"{'#':<3}{'动作':<14}{'版本':<6}{'方式':<6}{'存储':>10}  识别依据")
        for i, fn, r in rows:
            act = r.get('action', '')
            vno = r.get('version_no', '-')
            kind = {'delta': '增量', 'full': '全量'}.get(r.get('kind'), '-')
            stored = fmt_size(r.get('stored')) if r.get('stored') else '-'
            print(f"{i:<3}{act:<14}{str(vno):<6}{kind:<6}{stored:>10}  {r.get('identified', '')}")

        s = st.stats()
        print(f"\n统计: {s['files']} 个逻辑文件 / {s['versions']} 个版本 {s['kind_counts']}")
        print(f"逻辑总量 {fmt_size(s['logical_size'])} → 实际存储 {fmt_size(s['stored_size'])}")

        # ---- 逐版本内容校验：导出的每一版必须与原始文件逐字节一致 ----
        print("\n逐版本内容校验 (导出 vs 原始文件 MD5):")
        ok = bad = 0
        for fid_row in st.conn.execute(
                "SELECT file_id, filename FROM files WHERE deleted=0 ORDER BY created_time").fetchall():
            fid = fid_row[0]
            vs = st.file_versions(fid)
            for v in vs:
                vno, name = v[1], v[2]
                # 版本记录里的 name 是当时入库用的名称 → 反查原始 MD5
                hit = None
                for i, fn, r in rows:
                    if fn == name:
                        hit = i
                        break
                if hit is None:
                    continue
                exported = st.export(fid, vno)
                match = md5_of(exported) == origin[hit]
                ok, bad = ok + match, bad + (not match)
                print(f"  v{vno} [{name[:28]}...] {'✅ 一致' if match else '❌ 不一致!'} "
                      f"({fmt_size(v[4])})")
        print(f"校验结果: {ok} 通过, {bad} 失败")

        if merge:
            # 合并场景：必须恰好 1 个文件、版本数=文件数、且每个版本都有当时名称
            assert s['files'] == 1, f"期望1个逻辑文件, 实际{s['files']}"
            assert s['versions'] == len(files), f"期望{len(files)}个版本, 实际{s['versions']}"
            names = [v[2] for v in st.file_versions(
                st.conn.execute("SELECT file_id FROM files").fetchone()[0])]
            print(f"\n版本名称链(每次修改用的名字都被保留):")
            for i, n in enumerate(names, 1):
                print(f"  v{i}: {n[:52]}{'...' if len(n) > 52 else ''}")
            print("\n✅ 场景A通过: 6 个批次文件 → 1 张图 / 6 个版本, 内容零丢失")
        else:
            groups = st.similar_name_groups()
            print(f"\n查重-相似命名组: {len(groups)} 组")
            for proj, label, items in groups:
                print(f"  [{proj[:20]}...] {label[:30]}... → {len(items)} 个文件")
            assert any(len(items) >= 2 for _, _, items in groups), "应能发现批次号组"
            print("\n✅ 场景B通过: 用户选择新文件时, 查重窗口仍能发现它们同图(可一键并入)")
        return bad == 0
    finally:
        st.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    if not os.path.isdir(SRC):
        print(f"未找到测试目录: {SRC}")
        sys.exit(1)
    a = run(merge=True)
    b = run(merge=False)
    print(f"\n总结: 场景A {'✅' if a else '❌'}  场景B {'✅' if b else '❌'}")
    sys.exit(0 if (a and b) else 1)
