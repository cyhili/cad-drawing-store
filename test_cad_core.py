# -*- coding: utf-8 -*-
"""cad_core 引擎自测"""
import os, sys, random, sqlite3, shutil, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cad_core import Store, make_delta, apply_delta, norm_name, name_parts, title_similarity, migrate_v1

PASS = 0
FAIL = 0

def check(name, cond, extra=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name} {extra}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")

def w(path, data):
    with open(path, 'wb') as f:
        f.write(data)

print("== 1. 差量引擎往返 ==")
random.seed(42)
cases = []
a = os.urandom(100000); cases.append(("完全相同", a, a))
b = os.urandom(500000)
cases.append(("尾部追加", b, b + os.urandom(3000)))
cases.append(("头部追加", b, os.urandom(2000) + b))
m = bytearray(b)
for i in range(400000, 405000):
    m[i] = random.randint(0, 255)
cases.append(("中间局部修改", b, bytes(m)))
txt1 = ("".join(f"LINE {i} 0 0 {i} 100 0\n" for i in range(20000))).encode()
txt2 = txt1.replace(b"LINE 10000 ", b"LINE 99999 ", 1) + b"CIRCLE 1 2 3\n"
cases.append(("文本小改(DXF类)", txt1, txt2))
cases.append(("完全重写(应放弃差量)", b, os.urandom(500000)))
d = bytearray(b); del d[300000:350000]
cases.append(("删除中段", b, bytes(d)))
for name, old, new in cases:
    if old == new:
        check(name, make_delta(old, new) is None)
        continue
    dl = make_delta(old, new)
    if dl is None:
        check(f"{name} (差异过大→全量)", True, f"old={len(old)} new={len(new)}")
        continue
    try:
        back = apply_delta(old, dl)
        ratio = len(dl) / max(1, len(new)) * 100
        check(name, back == new, f"增量 {len(dl)}B = 新文件 {ratio:.2f}%")
    except Exception as e:
        check(name, False, str(e))

print("== 2. 名称归一化 ==")
check("平面图 vs 平面图v2", norm_name("平面图.dwg") == norm_name("平面图v2.dwg"))
check("A vs A-副本", norm_name("A.dwg") == norm_name("A-副本.dwg"))
check("A vs A(1)", norm_name("A.dwg") == norm_name("A(1).dwg"))
check("A vs B 不相等", norm_name("A.dwg") != norm_name("B.dwg"))

print("== 3. 存储引擎:身份识别/版本/去重 ==")
tmp = tempfile.mkdtemp()
db = os.path.join(tmp, 'test.db')
st = Store(db)
proj_dir = os.path.join(tmp, '项目A', '图纸')
os.makedirs(proj_dir)

f1 = os.path.join(proj_dir, '平面图.dwg')
base = os.urandom(300000)
w(f1, base)
r = st.add_file(f1)
check("首次入库", r['action'] == 'new-file' and r['identified'] == '新文件', r['identified'])
fid = r['file_id']

w(f1, base + b'V2DATA')          # 同名修改(尾部追加→应走增量)
r = st.add_file(f1)
check("同名修改→新版本(增量)", r['action'] == 'new-version' and r['kind'] == 'delta',
      f"v{r['version_no']} {r['kind']} {r.get('stored')}B")

f2 = os.path.join(proj_dir, '平面图v2.dwg')
shutil.copy(f1, f2)              # 改名未改内容
r = st.add_file(f2)
check("改名未改内容→rename", r['action'] == 'rename' and r['file_id'] == fid,
      f"{r.get('old_name')}→{r.get('new_name')}")

w(f2, base + b'V3DATA')          # 改名+改内容(此时当前名=平面图v2.dwg, 精确命中)
r = st.add_file(f2)
check("改名+改内容→同文件新版本", r['action'] == 'new-version' and r['file_id'] == fid,
      f"{r.get('identified')} v{r['version_no']} {r['kind']}")

f5 = os.path.join(proj_dir, '平面图_终版.dwg')
w(f5, base + b'FINAL')           # 相似命名(归一化同名)→ 挂到同一文件
r = st.add_file(f5)
check("相似命名→同文件新版本", r['action'] == 'new-version' and r['file_id'] == fid,
      f"{r.get('identified')} v{r['version_no']} {r['kind']}")

f3 = os.path.join(proj_dir, '立面图.dwg')
w(f3, os.urandom(200000))
r = st.add_file(f3)
check("新文件名→新文件", r['action'] == 'new-file' and r['file_id'] != fid, r['identified'])

proj_dir2 = os.path.join(tmp, '项目B', '图纸')
os.makedirs(proj_dir2)
f4 = os.path.join(proj_dir2, '平面图.dwg')
shutil.copy(f3, f4)              # 跨项目同内容
n_before = st.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0]
r = st.add_file(f4)
n_after = st.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0]
check("跨项目同内容→复用", '复用' in r.get('identified', ''), r.get('identified'))
check("复用后内容块数不变", n_after == n_before, f"{n_before}→{n_after}")

print("== 4. 版本还原/回滚 ==")
v1_raw = st.export(fid, 1)
latest_raw = st.export(fid)
check("v1可还原", len(v1_raw) == 300000)
check("当前=最新版本", latest_raw == base + b'FINAL')
r = st.rollback(fid, 1)
check("回滚到v1生成新版本", r['version_no'] == 5 and st.export(fid) == v1_raw, f"v{r['version_no']}")
check("版本链长度=5", len(st.file_versions(fid)) == 5)

print("== 4b. 内容完整性校验(C2) ==")
# 污染 v1 全量内容（用一段 zlib 压缩的无关数据替换 blob），导出应因 MD5 不匹配报错
import zlib as _zz
_cid = st.conn.execute("SELECT content_id FROM versions WHERE file_id=? AND version_no=1", (fid,)).fetchone()[0]
st.conn.execute("UPDATE contents SET blob=? WHERE content_id=?", (sqlite3.Binary(_zz.compress(os.urandom(300000), 6)), _cid))
st.conn.commit()
try:
    st.export(fid, 1)
    check("污染内容→导出报错(C2)", False, "未报错")
except ValueError:
    check("污染内容→导出报错(C2)", True)
except Exception as e:
    check("污染内容→导出报错(C2)", False, "非预期: " + str(e))

print("== 5. 查重报告 ==")
dups = st.duplicate_contents()
check("发现跨项目重复内容", len(dups) == 1, f"{len(dups)}组")
# force_new 模拟用户在歧义对话框选择"作为新文件" → 应留下相似命名组供查重
f6 = os.path.join(proj_dir, '重复图.dwg')
w(f6, b'Z' * 10000)
st.add_file(f6)
f7 = os.path.join(proj_dir, '重复图_副本.dwg')
w(f7, b'Z' * 10000 + b'X')
r = st.add_file(f7, force_new=True)
check("force_new→独立新文件", r['action'] == 'new-file', r['identified'])
gs = st.similar_name_groups()
check("相似命名组(重复图/重复图_副本)", any(len(items) >= 2 for _, _, items in gs), f"{len(gs)}组")

print("== 6. 删除/恢复/彻底删除 ==")
st.delete_file(fid)
rows, total, _, _ = st.list_files()
check("软删除后列表不含", all(r0[0] != fid for r0 in rows))
check("回收站有记录", any(d0[0] == fid for d0 in st.deleted_list()))
st.restore_file(fid)
rows, _, _, _ = st.list_files()
check("恢复后列表含", any(r0[0] == fid for r0 in rows))
st.delete_file(fid, purge=True)
check("彻底删除后无版本", st.file_versions(fid) == [])

print("== 7. V1→V2 迁移 ==")
v1db = os.path.join(tmp, 'v1.db')
c1 = sqlite3.connect(v1db)
c1.executescript("""
CREATE TABLE drawings (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT, original_path TEXT,
  file_ext TEXT, file_size INTEGER, stored_size INTEGER, content BLOB, compress_method TEXT,
  md5_hash TEXT, category TEXT, project TEXT, description TEXT, created_time TEXT, modified_time TEXT);
CREATE TABLE drawings_meta (id INTEGER PRIMARY KEY, filename TEXT, original_path TEXT,
  file_ext TEXT, file_size INTEGER, stored_size INTEGER, compress_method TEXT, md5_hash TEXT,
  category TEXT, project TEXT, description TEXT, created_time TEXT, modified_time TEXT);
CREATE TABLE deleted_log (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT, project TEXT,
  file_ext TEXT, file_size INTEGER, md5_hash TEXT, original_path TEXT, deleted_time TEXT);
""")
import zlib as _z, hashlib as _h
def v1row(fn, proj, data, t):
    comp = _z.compress(data, 6)
    return (fn, '', os.path.splitext(fn)[1], len(data), len(comp), comp,
            'zlib', _h.md5(data).hexdigest(), '', proj, '', t, t)
data_x = os.urandom(50000)
rows = [
    v1row('平面图.dwg', '项目A\\图纸', data_x, '2026-01-01 10:00:00'),
    v1row('平面图.dwg', '项目A\\图纸', os.urandom(50000), '2026-02-01 10:00:00'),  # 同名不同内容→2版本
    v1row('标准件.dwg', '项目B', data_x, '2026-01-05 10:00:00'),                     # 同内容→去重
]
for i, r in enumerate(rows, 1):
    c1.execute("INSERT INTO drawings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (i,) + r)
    c1.execute("INSERT INTO drawings_meta VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (i,) + r[:5] + r[6:])
c1.commit(); c1.close()
migrate_v1(v1db, progress_cb=lambda m: None)
st2 = Store(v1db)
s = st2.stats()
check("迁移后2个文件", s['files'] == 2, f"{s['files']}")
check("内容块去重为2", s['contents'] == 2, f"{s['contents']}")
frow = st2.conn.execute("SELECT file_id FROM files WHERE filename='平面图.dwg'").fetchone()
vs = st2.file_versions(frow[0])
check("同名不同内容→2个版本", len(vs) == 2, f"{len(vs)}版")
check("v1内容正确", st2.export(frow[0], 1) == data_x)
bak = st2.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drawings_v1_bak'").fetchone()
check("V1备份表已保留(防丢失)", bak is not None)
check("迁移前已文件级冷备", os.path.exists(v1db + '.v1bak'))
st2.close()

st.close()
shutil.rmtree(tmp, ignore_errors=True)

print("== 8. 批次号模糊匹配 + 增量门槛放宽 ==")
# 8a. name_parts / title_similarity 行为
check("批次头/标题拆分", name_parts('L6-10第二次：某工程施工图.dwg') == ('l6-10第二次', '某工程施工图'),
      str(name_parts('L6-10第二次：某工程施工图.dwg')))
check("同标题不同批次→高相似", title_similarity('L6-10第二次：某工程施工图.dwg', 'L7-21第二次：某工程施工图.dwg') >= 0.9,
      f"{title_similarity('L6-10第二次：某工程施工图.dwg', 'L7-21第二次：某工程施工图.dwg'):.3f}")
check("一层/二层平面图→低相似(不误合并)", title_similarity('一层平面图.dwg', '二层平面图.dwg') < 0.9,
      f"{title_similarity('一层平面图.dwg', '二层平面图.dwg'):.3f}")
check("无分隔符→按全名比较且不误合并", title_similarity('平面图.dwg', '立面图.dwg') < 0.9,
      f"{title_similarity('平面图.dwg', '立面图.dwg'):.3f}")
check("标题过短→0", title_similarity('A.dwg', 'B.dwg') == 0.0)

# 8b. 批次号不同+标题相同 → 歧义待确认 → 用户确认后合并为新版本
tmp2 = tempfile.mkdtemp()
db2 = os.path.join(tmp2, 'fuzzy.db')
st3 = Store(db2)
pdir = os.path.join(tmp2, '图纸')
os.makedirs(pdir)
title = '某工程施工图'
fa = os.path.join(pdir, 'L6-10第二次：%s.dwg' % title)
fb = os.path.join(pdir, 'L7-21第二次：%s.dwg' % title)
fc = os.path.join(pdir, 'L9-3第二次：%s.dwg' % title)
w(fa, os.urandom(400000))
ra = st3.add_file(fa)
fid_b = ra['file_id']
fb_raw = os.urandom(400000)          # 内容完全不同(模拟DWG压缩格式整体重写)
w(fb, fb_raw)
rb = st3.add_file(fb)                # 无回调 → 返回 ambiguous
check("批次号不同+标题相同→歧义待确认", rb['action'] == 'ambiguous' and len(rb.get('candidates', [])) == 1,
      f"{rb.get('action')} {[c[2] for c in rb.get('candidates', [])]}")
rb2 = st3.add_file(fb, on_ambiguous=lambda cands, fn, fp: cands[0][0])  # 用户确认合并
check("确认后→同文件新版本", rb2['action'] == 'new-version' and rb2['file_id'] == fid_b,
      f"v{rb2['version_no']} {rb2['kind']} {rb2.get('identified')}")
check("模糊版本内容可完整还原", st3.export(fid_b, 2) == fb_raw)

# 8c. 增量门槛放宽：差异约70%的差量现在存为增量(旧门槛50%会拒)
db3 = os.path.join(tmp2, 'thresh.db')
st4 = Store(db3)
pdir4 = os.path.join(tmp2, '图纸4')
os.makedirs(pdir4)
fx = os.path.join(pdir4, '门槛测试.dwg')
head, tail = os.urandom(100000), os.urandom(20000)
w(fx, head + os.urandom(280000) + tail)
st4.add_file(fx)
new_raw = head + os.urandom(280000) + tail
w(fx, new_raw)
r_th = st4.add_file(fx)
check("约70%差异→存增量(新门槛90%)", r_th['kind'] == 'delta',
      f"{r_th['kind']} stored={r_th.get('stored')}B size={r_th.get('size')}B")
check("增量版本还原一致", st4.export(r_th['file_id'], 2) == new_raw)
st4.close()

# 8d. 查重分组覆盖批次号模式(用户选择"作为新文件"后的补救通道)
w(fc, os.urandom(400000))
st3.add_file(fc, force_new=True)
gs2 = st3.similar_name_groups()
check("相似命名组覆盖批次号模式", any(len(items) >= 2 for _, _, items in gs2), f"{len(gs2)}组")
st3.close()
shutil.rmtree(tmp2, ignore_errors=True)

print(f"\n结果: {PASS} 通过, {FAIL} 失败")
sys.exit(1 if FAIL else 0)
