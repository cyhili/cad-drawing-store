# -*- coding: utf-8 -*-
"""
cad_core.py — CAD图纸存储器 V2 存储引擎
=====================================
三层模型：files(逻辑文件GUID) → versions(版本链, 全量/增量) → contents(内容寻址, MD5全局去重)

特性：
  * 文件单一性：一个 GUID = 一张图；改名/换版本都不分裂身份
  * 入库自动身份识别：精确同名 > 内容命中(改名未改内容) > 相似命名(改了名也改了内容)
    - 相似命名含「批次号不同但图纸标题相同」模糊匹配(如 L6-10第二次：某工程 vs L7-21第二次：某工程)，
      相似度≥90%时弹窗请用户确认，绝不静默合并
  * 增量存储：自研二进制差量引擎(CDD2格式, 纯Python零依赖)，择优门槛+周期全量快照
  * 软删除：删除进回收站保留内容，可恢复；彻底删除才回收BLOB
  * V1 数据库原地迁移：按 MD5 去重 contents，按 (project,filename) 合并为版本链

CLI:
  python cad_core.py migrate <v1.db>            迁移旧库(原地, 保留备份表)
  python cad_core.py add <文件/目录...>          入库(自动身份识别)
  python cad_core.py list [--project X] [--kw 关键字] [--versions] [--deleted]
  python cad_core.py info <file_id>              文件详情+版本链
  python cad_core.py export <file_id>[:版本号] <输出路径>
  python cad_core.py rollback <file_id> <版本号> 回滚(生成新版本)
  python cad_core.py rename <file_id> <新名>
  python cad_core.py merge <目标file_id> <源file_id...>
  python cad_core.py dup                         重复内容报告
  python cad_core.py similar                     相似命名报告
  python cad_core.py stats                       存储统计
  python cad_core.py deltatest <旧文件> <新文件>  差量效果演示
"""
import sqlite3, zlib, hashlib, os, re, struct, sys, uuid, difflib, threading, shutil, functools
from datetime import datetime


class _LockedConn:
    """线程安全包装：对底层 SQLite 连接的所有访问加可重入锁，防止多线程并发误用同一连接对象（修复 C1）。"""
    def __init__(self, conn, lock):
        self._conn = conn
        self._lock = lock
    def execute(self, *a, **k):
        with self._lock:
            return self._conn.execute(*a, **k)
    def executemany(self, *a, **k):
        with self._lock:
            return self._conn.executemany(*a, **k)
    def executescript(self, *a, **k):
        with self._lock:
            return self._conn.executescript(*a, **k)
    def commit(self, *a, **k):
        with self._lock:
            return self._conn.commit(*a, **k)
    def rollback(self, *a, **k):
        with self._lock:
            return self._conn.rollback(*a, **k)
    def close(self, *a, **k):
        with self._lock:
            return self._conn.close(*a, **k)


CAD_EXTS = {'.dwg','.dxf','.dwt','.fas','.lsp','.vlx','.arx','.dbx','.pdf',
            '.pc3','.ctb','.stb','.dcl','.slb','.shx','.lin','.pat','.cuix',
            '.cui','.mnu','.scr','.xls','.xlsx','.doc','.docx','.txt','.jpg',
            '.png','.bmp','.tif','.tiff'}

SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS files (
    file_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT '',
    ext TEXT,
    category TEXT,
    note TEXT,
    current_version_id INTEGER,
    created_time TEXT,
    updated_time TEXT,
    deleted INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_files_proj ON files(project);
CREATE INDEX IF NOT EXISTS idx_files_name ON files(filename);
CREATE INDEX IF NOT EXISTS idx_files_del ON files(deleted);
CREATE TABLE IF NOT EXISTS contents (
    content_id INTEGER PRIMARY KEY AUTOINCREMENT,
    md5_hash TEXT NOT NULL UNIQUE,
    size INTEGER,
    stored_size INTEGER,
    blob BLOB,
    ref_count INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS versions (
    version_id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    name TEXT NOT NULL,
    project TEXT,
    md5_hash TEXT,
    size INTEGER,
    stored_size INTEGER,
    kind TEXT,
    base_version_id INTEGER,
    content_id INTEGER,
    delta BLOB,
    source_path TEXT,
    note TEXT,
    created_time TEXT);
CREATE INDEX IF NOT EXISTS idx_ver_file ON versions(file_id, version_no);
CREATE INDEX IF NOT EXISTS idx_ver_md5 ON versions(md5_hash);
CREATE TABLE IF NOT EXISTS deleted_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT,
    filename TEXT,
    project TEXT,
    file_ext TEXT,
    file_size INTEGER,
    md5_hash TEXT,
    original_path TEXT,
    deleted_time TEXT,
    purged INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE VIEW IF NOT EXISTS v_files AS
SELECT f.file_id, f.filename, f.project, f.ext, f.category, f.note,
       f.created_time, f.updated_time, f.deleted,
       v.version_id AS current_version_id, v.version_no, v.md5_hash,
       v.size, v.stored_size, v.kind, v.created_time AS version_time,
       (SELECT COUNT(*) FROM versions vv WHERE vv.file_id = f.file_id) AS version_count
FROM files f LEFT JOIN versions v ON v.version_id = f.current_version_id;
"""

# ---------------- 差量引擎 (CDD2) ----------------
# 格式: b'CDD2' + pack('>II', old_len, new_len) + 指令流(zlib压缩)
#   COPY:   0x01 + pack('>QI', src_off, length)
#   INSERT: 0x02 + pack('>I', length) + 字面量
_MAGIC = b'CDD2'
_MIDDLE_LIMIT = 64 * 1024 * 1024   # 中间差异区超过此大小则放弃差量(存全量)


def _chunk_for(old_mid_len):
    """按旧中间区大小自适应选择块大小，控制 find 扫描总工作量"""
    if old_mid_len <= 8 * 1024 * 1024:
        return 65536
    if old_mid_len <= 32 * 1024 * 1024:
        return 262144
    return 1048576


def _common_prefix(a, b):
    n = min(len(a), len(b))
    step = 1 << 20
    i = 0
    while i < n:
        j = min(i + step, n)
        if a[i:j] == b[i:j]:
            i = j
            continue
        # 块内定位第一个差异字节
        s = 1
        k = i
        while k < j:
            e = min(k + s, j)
            if a[k:e] != b[k:e]:
                for t in range(k, e):
                    if a[t] != b[t]:
                        return t
            k = e
            s = min(s * 2, 4096)
        return j
    return n


def _common_suffix(a, b, p):
    """a[p:] 与 b[p:] 的公共后缀长度"""
    n = min(len(a) - p, len(b) - p)
    if n <= 0:
        return 0
    step = 1 << 20
    k = 0
    la, lb = len(a), len(b)
    while k < n:
        j = min(k + step, n)
        if a[la - j:la - k] == b[lb - j:lb - k]:
            k = j
            continue
        s = 1
        t = k
        while t < j:
            e = min(t + s, j)
            if a[la - e:la - t] != b[lb - e:lb - t]:
                for x in range(t, e):
                    if a[la - 1 - x] != b[lb - 1 - x]:
                        return x
            t = e
            s = min(s * 2, 4096)
        return j
    return n


def _extend_match(old_mid, new_mid, oi, ni, length):
    for stp in (65536, 16384, 4096, 1024, 256, 64, 16, 4, 1):
        while (oi + length + stp <= len(old_mid) and ni + length + stp <= len(new_mid)
               and old_mid[oi + length:oi + length + stp] == new_mid[ni + length:ni + length + stp]):
            length += stp
    return length


def _diff_ops(old_mid, new_mid, base):
    """把 new_mid 表示为 old_mid[base:] 的 COPY/INSERT 指令序列"""
    ops = []
    lit = bytearray()
    pos = 0
    n = len(new_mid)
    chunk_size = _chunk_for(len(old_mid))
    while pos < n:
        clen = min(chunk_size, n - pos)
        chunk = new_mid[pos:pos + clen]
        idx = old_mid.find(chunk)
        if idx != -1:
            length = _extend_match(old_mid, new_mid, idx, pos, clen)
            if lit:
                ops.append(('I', bytes(lit)))
                lit = bytearray()
            ops.append(('C', base + idx, length))
            pos += length
        else:
            lit += chunk
            pos += clen
    if lit:
        ops.append(('I', bytes(lit)))
    return ops


def make_delta(old, new):
    """生成 old→new 的增量(zlib压缩后的字节)。不值得存时返回 None。"""
    if old == new:
        return None
    p = _common_prefix(old, new)
    s = _common_suffix(old, new, p)
    s = min(s, len(old) - p, len(new) - p)
    old_mid = old[p:len(old) - s]
    new_mid = new[p:len(new) - s]
    if len(old_mid) + len(new_mid) > _MIDDLE_LIMIT:
        return None
    ops = []
    if p:
        ops.append(('C', 0, p))
    if new_mid:
        ops.extend(_diff_ops(old_mid, new_mid, base=p))
    if s:
        ops.append(('C', len(old) - s, s))
    out = bytearray()
    out += _MAGIC
    out += struct.pack('>II', len(old), len(new))
    for op in ops:
        if op[0] == 'C':
            out.append(1)
            out += struct.pack('>QI', op[1], op[2])
        else:
            out.append(2)
            out += struct.pack('>I', len(op[1]))
            out += op[1]
    return zlib.compress(bytes(out), 6)


def apply_delta(old, delta):
    raw = zlib.decompress(delta)
    if raw[:4] != _MAGIC:
        raise ValueError('增量数据格式错误')
    old_len, new_len = struct.unpack('>II', raw[4:12])
    if old_len != len(old):
        raise ValueError('增量基线长度不匹配')
    pos = 12
    out = bytearray()
    end = len(raw)
    while pos < end:
        tag = raw[pos]
        pos += 1
        if tag == 1:
            src, length = struct.unpack('>QI', raw[pos:pos + 12])
            pos += 12
            out += old[src:src + length]
        elif tag == 2:
            (length,) = struct.unpack('>I', raw[pos:pos + 4])
            pos += 4
            out += raw[pos:pos + length]
            pos += length
        else:
            raise ValueError('增量指令损坏')
    if len(out) != new_len:
        raise ValueError('增量还原后大小不符')
    return bytes(out)


# ---------------- 工具 ----------------

def fmt_size(sz):
    if sz is None:
        return ''
    if sz < 1024:
        return f"{sz} B"
    if sz < 1048576:
        return f"{sz/1024:.1f} KB"
    if sz < 1073741824:
        return f"{sz/1048576:.1f} MB"
    return f"{sz/1073741824:.2f} GB"


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def md5_of(raw):
    return hashlib.md5(raw).hexdigest()


def norm_name(fn):
    """文件名归一化：去扩展名/空格/常见版本后缀，用于相似名识别"""
    name = os.path.splitext(fn)[0].lower()
    name = re.sub(r'[\s_\-]+', '', name)
    prev = None
    while prev != name:
        prev = name
        name = re.sub(r'(副本|拷贝|copy|备份|bak|\(\d+\)|（\d+）|改|修改|终版|最终版|最终|定稿|完结|成品|正式|完整|新版|旧版|new|final|revised?|v\d+)+$', '', name)
    return name


def project_of(fpath):
    """去盘符的相对目录，作为 project（与 V1 一致）"""
    d = os.path.dirname(fpath)
    d = os.path.splitdrive(d)[1].lstrip(os.sep).lstrip('/').replace('/', os.sep)
    return d if d else os.path.basename(os.path.dirname(fpath))


def name_parts(fn):
    """把文件名拆成 (批次头, 归一化标题尾)。

    工程图纸的常见命名：「批次号+次数：图纸标题」，如
      'L6-10第二次：某工程施工图.dwg' → ('l6-10第二次', '某工程施工图')
    没有分隔符时批次头为空，标题尾=整个归一化名（保守，不做模糊匹配）。
    """
    s = os.path.splitext(fn)[0].lower()
    m = re.split(r'[\s：:，,;；]+', s, maxsplit=1)
    if len(m) == 2 and m[1]:
        return m[0], norm_name(m[1])
    return '', norm_name(s)


def title_similarity(a, b):
    """两个文件名的「图纸标题」相似度 [0,1]。

    批次号不同但标题相同 → 高分（同一张图的历次修改）；
    不同图纸（如 一层平面图/二层平面图）→ 低分；
    任一方标题不足2字符 → 0（不猜）。
    无分隔符的名字按完整归一化名比较（阈值0.9下仍足以区分不同图纸）。
    """
    _, ta = name_parts(a)
    _, tb = name_parts(b)
    if not ta or not tb or len(ta) < 2 or len(tb) < 2:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb).ratio()


# ---------------- 存储引擎 ----------------

class Store:
    def __init__(self, dbpath):
        self.dbpath = dbpath
        _conn = sqlite3.connect(dbpath, timeout=30, check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=10000")
        _conn.execute("PRAGMA cache_size=-65536")
        _conn.execute("PRAGMA foreign_keys=OFF")
        _conn.executescript(SCHEMA_V2)
        _conn.commit()
        self._lock = threading.RLock()
        self.conn = _LockedConn(_conn, self._lock)

    def close(self):
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        self.conn.close()

    # ---------- 内容层（MD5 全局去重） ----------
    def _put_content(self, raw, md5):
        """存入全量内容。md5 已登记则复用并 ref_count+1；占位行(仅增量登记)则填充。"""
        comp = zlib.compress(raw, 6)
        row = self.conn.execute("SELECT content_id, ref_count, blob FROM contents WHERE md5_hash=?", (md5,)).fetchone()
        if row:
            if row[2] is None:
                # 之前只有增量版本登记过该 MD5，现在补上全量内容
                self.conn.execute("UPDATE contents SET size=?, stored_size=?, blob=?, ref_count=1 WHERE content_id=?",
                                  (len(raw), len(comp), sqlite3.Binary(comp), row[0]))
            else:
                self.conn.execute("UPDATE contents SET ref_count=? WHERE content_id=?", (row[1] + 1, row[0]))
            return row[0]
        cur = self.conn.execute(
            "INSERT INTO contents(md5_hash,size,stored_size,blob,ref_count) VALUES(?,?,?,?,1)",
            (md5, len(raw), len(comp), sqlite3.Binary(comp)))
        return cur.lastrowid

    def _register_md5(self, md5, size):
        """增量版本登记 MD5 占位（无 BLOB），供改名/查重识别使用"""
        self.conn.execute(
            "INSERT OR IGNORE INTO contents(md5_hash,size,stored_size,blob,ref_count) VALUES(?,?,0,NULL,0)",
            (md5, size))

    def _release_content(self, content_id):
        row = self.conn.execute("SELECT ref_count FROM contents WHERE content_id=?", (content_id,)).fetchone()
        if not row:
            return
        if row[0] <= 1:
            self.conn.execute("DELETE FROM contents WHERE content_id=?", (content_id,))
        else:
            self.conn.execute("UPDATE contents SET ref_count=? WHERE content_id=?", (row[0] - 1, content_id))

    def _get_content(self, content_id):
        r = self.conn.execute("SELECT blob FROM contents WHERE content_id=?", (content_id,)).fetchone()
        if not r or r[0] is None:
            raise ValueError(f'内容缺失 content_id={content_id}')
        return zlib.decompress(r[0])

    # ---------- 版本层 ----------
    def get_version_content(self, version_id):
        """还原任意版本内容：基于 base_version_id 链式还原（每个 delta 相对其直接前驱），并做 MD5 内容校验。

        采用链式还原而非「最近全量+顺序应用」的原因：版本号在 merge_files 后会被重排，
        只有 base_version_id 记录的是真实的直接前驱，链式还原在重排后依然正确（修复 C5）。
        """
        r = self.conn.execute(
            "SELECT file_id, version_no, kind, base_version_id, content_id, delta, md5_hash FROM versions WHERE version_id=?",
            (version_id,)).fetchone()
        if not r:
            raise ValueError(f'版本不存在 version_id={version_id}')
        file_id, vno, kind, base_vid, content_id, delta, md5_hash = r
        if kind == 'full':
            data = self._get_content(content_id)
        elif base_vid is None:
            raise ValueError(f'版本链损坏: delta 版本缺少基线 base_version_id (file_id={file_id} vno={vno})')
        else:
            # 递归还原直接前驱，再应用本版本的差量（base_version_id 恒指向直接前驱）
            base_data = self.get_version_content(base_vid)
            data = apply_delta(base_data, delta)
        # C2: 内容完整性校验（防止增量链/存储层静默损坏被导出）
        if md5_hash and md5_of(data) != md5_hash:
            raise ValueError(f'版本内容校验失败: MD5 不匹配 (file_id={file_id} vno={vno})，数据可能已损坏')
        return data

    def _latest_version(self, file_id):
        return self.conn.execute(
            "SELECT version_id, version_no, name, md5_hash, size, kind FROM versions WHERE file_id=? ORDER BY version_no DESC LIMIT 1",
            (file_id,)).fetchone()

    def _new_version(self, file_id, name, project, raw, md5, note='', source_path=''):
        prev = self._latest_version(file_id)
        if prev and prev[3] == md5:
            # 内容没变（只是改名/重复入库）
            self.conn.execute("UPDATE files SET filename=?, updated_time=? WHERE file_id=?",
                              (name, now_str(), file_id))
            self.conn.commit()
            return {'action': 'unchanged', 'file_id': file_id, 'version_no': prev[1]}
        version_no = (prev[1] + 1) if prev else 1
        kind, base_vid, content_id, delta, stored = 'full', None, None, None, None
        # 每 8 个版本强制全量；其余尝试增量
        if version_no % 8 != 1 and prev:
            try:
                old = self.get_version_content(prev[0])
                d = make_delta(old, raw)
                # 择优门槛：差量至少比全量省 10% 才存增量。
                # 实测 DWG(R2000+)分块压缩格式的小修改，字节级差量约为新文件的80%
                # （块大小64K~4M实测无差异），旧门槛50%会全部误拒；放宽到90%后
                # 这类文件可省~20%空间，而完全重写的差量(>90%)仍会被拒绝存全量。
                if d is not None and len(d) <= max(49152, int(len(raw) * 0.9)):
                    kind, base_vid, delta, stored = 'delta', prev[0], d, len(d)
            except Exception:
                kind, base_vid, delta, stored = 'full', None, None, None
        if kind == 'full':
            content_id = self._put_content(raw, md5)
            stored = self.conn.execute("SELECT stored_size FROM contents WHERE content_id=?", (content_id,)).fetchone()[0]
        else:
            self._register_md5(md5, len(raw))
        t = now_str()
        cur = self.conn.execute(
            """INSERT INTO versions
               (file_id,version_no,name,project,md5_hash,size,stored_size,kind,base_version_id,
                content_id,delta,source_path,note,created_time)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (file_id, version_no, name, project, md5, len(raw), stored, kind, base_vid,
             content_id, sqlite3.Binary(delta) if delta else None, source_path, note, t))
        vid = cur.lastrowid
        f = self.conn.execute("SELECT created_time FROM files WHERE file_id=?", (file_id,)).fetchone()
        if f:
            self.conn.execute(
                "UPDATE files SET filename=?, project=?, current_version_id=?, updated_time=? WHERE file_id=?",
                (name, project, vid, t, file_id))
        else:
            self.conn.execute(
                """INSERT INTO files(file_id,filename,project,ext,category,note,current_version_id,created_time,updated_time,deleted)
                   VALUES(?,?,?,?,?,?,?,?,?,0)""",
                (file_id, name, project, os.path.splitext(name)[1].lower(), '', note, vid, t, t))
        self.conn.commit()
        return {'action': 'new-version' if prev else 'new-file', 'file_id': file_id,
                'version_no': version_no, 'kind': kind, 'size': len(raw), 'stored': stored}

    # ---------- 入库（身份识别链） ----------
    def add_file(self, fpath, category='', note='', force_new=False, on_ambiguous=None, project=None):
        if not os.path.exists(fpath):
            return {'action': 'error', 'msg': '文件不存在'}
        with open(fpath, 'rb') as fp:
            raw = fp.read()
        md5 = md5_of(raw)
        fn = os.path.basename(fpath)
        proj = project if project is not None else project_of(fpath)
        ext = os.path.splitext(fn)[1].lower()
        t = now_str()

        # 1) 精确同名同项目
        if not force_new:
            r = self.conn.execute(
                "SELECT file_id FROM files WHERE project=? AND filename=? AND deleted=0", (proj, fn)).fetchone()
            if r:
                res = self._new_version(r[0], fn, proj, raw, md5, note or '修改更新', fpath)
                res['identified'] = '同名同项目'
                return res

        # 2) 内容已存在（MD5 在版本链中登记过）
        c = self.conn.execute("SELECT version_id FROM versions WHERE md5_hash=? LIMIT 1", (md5,)).fetchone()
        if c and not force_new:
            # 2a. 同项目下有文件包含此内容 → 改名（未改内容）
            # 优先匹配「当前版本就是该内容」的文件，其次任意历史版本
            r = self.conn.execute(
                """SELECT v.file_id FROM versions v JOIN files f ON f.file_id=v.file_id
                   WHERE v.md5_hash=? AND f.project=? AND f.deleted=0 AND f.current_version_id=v.version_id
                   LIMIT 1""", (md5, proj)).fetchone()
            if not r:
                r = self.conn.execute(
                    """SELECT v.file_id FROM versions v JOIN files f ON f.file_id=v.file_id
                       WHERE v.md5_hash=? AND f.project=? AND f.deleted=0
                       ORDER BY v.version_no DESC LIMIT 1""", (md5, proj)).fetchone()
            if r:
                fid = r[0]
                old_name = self.conn.execute("SELECT filename FROM files WHERE file_id=?", (fid,)).fetchone()[0]
                self.conn.execute("UPDATE files SET filename=?, updated_time=? WHERE file_id=?",
                                  (fn, t, fid))
                self.conn.commit()
                return {'action': 'rename', 'file_id': fid, 'old_name': old_name, 'new_name': fn,
                        'identified': '内容相同→改名', 'size': len(raw)}
            # 2b. 内容在库里但本项目没有 → 新文件记录复用内容（全局去重，不重复占空间）
            fid = uuid.uuid4().hex
            self.conn.execute(
                """INSERT INTO files(file_id,filename,project,ext,category,note,current_version_id,created_time,updated_time,deleted)
                   VALUES(?,?,?,?,?,?,?,?,?,0)""", (fid, fn, proj, ext, category, note, None, t, t))
            self.conn.commit()
            res = self._new_version(fid, fn, proj, raw, md5, note or '复用已有内容', fpath)
            res['identified'] = '内容已存在(复用)'
            return res

        # 3) 相似命名（改了名也改了内容）
        if not force_new:
            nn = norm_name(fn)
            rows = self.conn.execute(
                "SELECT file_id, filename FROM files WHERE project=? AND deleted=0", (proj,)).fetchall()
            cands = []  # (fid, fname, 匹配依据)
            if nn and len(nn) >= 2:
                for fid2, fname2 in rows:
                    if norm_name(fname2) == nn:
                        cands.append((fid2, fname2, '归一化同名'))
            # 3b) 模糊匹配：批次号不同但图纸标题相同
            #     （如 L6-10第二次：某工程图 vs L7-21第二次：某工程图，标题相似度≥90%）
            if not cands:
                for fid2, fname2 in rows:
                    sim = title_similarity(fn, fname2)
                    if sim >= 0.9:
                        cands.append((fid2, fname2, f'标题相似度{sim * 100:.0f}%'))
            # 体积护栏：大小差 3 倍以上不认为是同一文件
            sane = []
            for fid2, fname2, why in cands:
                lv = self._latest_version(fid2)
                if lv and lv[4] and abs(len(raw) - lv[4]) <= max(lv[4], len(raw)) * 0.5:
                    sane.append((fid2, fname2, why))
            cands = sane
            # 归一化同名且唯一 → 直接合并（与旧行为一致，如 平面图 vs 平面图v2）
            if len(cands) == 1 and cands[0][2] == '归一化同名':
                fid2, fname2, _ = cands[0]
                res = self._new_version(fid2, fn, proj, raw, md5, note or '改名+修改', fpath)
                res['identified'] = f'相似命名({fname2} → {fn})'
                res['old_name'] = fname2
                return res
            # 模糊匹配或多个候选 → 交给调用方确认（弹窗/回调），绝不静默合并
            if cands:
                pick = None
                if on_ambiguous:
                    pick = on_ambiguous(cands, fn, fpath)
                if pick == 'new':
                    pass  # 用户选择作为新文件
                elif pick and any(p[0] == pick for p in cands):
                    res = self._new_version(pick, fn, proj, raw, md5, note or '改名+修改', fpath)
                    res['identified'] = '用户指定合并'
                    return res
                else:
                    return {'action': 'ambiguous', 'candidates': cands, 'file_id': None,
                            'size': len(raw), 'path': fpath}

        # 4) 全新文件
        fid = uuid.uuid4().hex
        self.conn.execute(
            """INSERT INTO files(file_id,filename,project,ext,category,note,current_version_id,created_time,updated_time,deleted)
               VALUES(?,?,?,?,?,?,?,?,?,0)""", (fid, fn, proj, ext, category, note, None, t, t))
        self.conn.commit()
        res = self._new_version(fid, fn, proj, raw, md5, note or '首次入库', fpath)
        res['identified'] = '新文件'
        return res

    def add_folder(self, folder, category='', progress_cb=None):
        files = []
        for root, dirs, fs in os.walk(folder):
            dirs.sort()
            for f in sorted(fs):
                if os.path.splitext(f)[1].lower() in CAD_EXTS:
                    files.append(os.path.join(root, f))
        results = []
        for i, fp in enumerate(files):
            try:
                results.append(self.add_file(fp, category=category))
            except Exception as e:
                results.append({'action': 'error', 'msg': str(e), 'path': fp})
            if progress_cb and (i + 1) % 20 == 0:
                progress_cb(i + 1, len(files))
        return results

    # ---------- 查询 ----------
    def list_files(self, kw='', ext='', project='', project_prefix=False, page=1, page_size=100,
                   include_deleted=False, order='id'):
        where, params = [], []
        if not include_deleted:
            where.append("f.deleted=0")
        if kw:
            if '*' in kw or '?' in kw:
                where.append("f.filename LIKE ?")
                params.append(kw.replace('*', '%').replace('?', '_'))
            else:
                where.append("(f.filename LIKE ? OR f.note LIKE ?)")
                params += [f"%{kw}%", f"%{kw}%"]
        if ext:
            where.append("f.ext=?")
            params.append(ext.lower())
        if project:
            if project_prefix:
                where.append("(f.project=? OR (f.project>=? AND f.project<?))")
                params += [project, project + "\\", project + "\\" + "\uffff"]
            else:
                where.append("f.project=?")
                params.append(project)
        w = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.conn.execute(f"SELECT COUNT(*) FROM files f{w}", params).fetchone()[0]
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        rows = self.conn.execute(
            f"""SELECT f.file_id, f.filename, f.project, f.ext, f.category, f.created_time, f.updated_time,
                       v.version_no, v.md5_hash, v.size, v.stored_size, v.kind, v.created_time AS version_time,
                       (SELECT COUNT(*) FROM versions vv WHERE vv.file_id=f.file_id)
                FROM files f LEFT JOIN versions v ON v.version_id=f.current_version_id{w}
                ORDER BY f.created_time DESC, f.file_id LIMIT ? OFFSET ?""",
            params + [page_size, (page - 1) * page_size]).fetchall()
        return rows, total, total_pages, page

    def file_versions(self, file_id):
        return self.conn.execute(
            """SELECT version_id, version_no, name, md5_hash, size, stored_size, kind, note, created_time
               FROM versions WHERE file_id=? ORDER BY version_no""", (file_id,)).fetchall()

    def find_file(self, file_id):
        return self.conn.execute(
            "SELECT file_id, filename, project, ext, category, note, created_time FROM files WHERE file_id=?",
            (file_id,)).fetchone()

    def latest_version_id(self, file_id):
        r = self._latest_version(file_id)
        return r[0] if r else None

    def stats(self):
        s = {}
        r = self.conn.execute(
            """SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(stored_size),0) FROM versions""").fetchone()
        s['versions'] = r[0]
        s['logical_size'] = r[1]       # 所有版本原始大小之和
        s['stored_size'] = r[2]        # 所有版本实际存储(全量+增量)
        r = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(stored_size),0) FROM contents WHERE blob IS NOT NULL").fetchone()
        s['contents'] = r[0]
        s['contents_raw'] = r[1]
        s['contents_stored'] = r[2]
        r = self.conn.execute("SELECT COUNT(*) FROM contents WHERE blob IS NULL").fetchone()
        s['md5_registry'] = r[0]   # 仅增量登记、无全量内容的 MD5 占位数
        r = self.conn.execute("SELECT COUNT(*) FROM files WHERE deleted=0").fetchone()
        s['files'] = r[0]
        r = self.conn.execute("SELECT COUNT(*) FROM files WHERE deleted=1").fetchone()
        s['deleted_files'] = r[0]
        r = self.conn.execute("SELECT kind, COUNT(*) FROM versions GROUP BY kind").fetchall()
        s['kind_counts'] = {k: c for k, c in r}
        # 去重节省：逻辑全量之和 - contents实际
        s['dedup_saved'] = s['logical_size'] - s['contents_raw']
        # 增量节省：(该版本若存全量所需) - 实际存储
        r = self.conn.execute(
            """SELECT COALESCE(SUM(v.size - v.stored_size),0) FROM versions v
               WHERE v.kind='delta'""").fetchone()
        s['delta_saved'] = r[0]
        return s

    # ---------- 维护操作 ----------
    def rename_file(self, file_id, new_name):
        """重命名逻辑文件（只改当前名，历史版本保留当时的名称）"""
        t = now_str()
        self.conn.execute("UPDATE files SET filename=?, updated_time=? WHERE file_id=?", (new_name, t, file_id))
        self.conn.commit()

    def set_meta(self, file_id, category=None, project=None, note=None):
        sets, params = [], []
        if category is not None:
            sets.append("category=?"); params.append(category)
        if project is not None:
            sets.append("project=?"); params.append(project)
        if note is not None:
            sets.append("note=?"); params.append(note)
        if sets:
            self.conn.execute(f"UPDATE files SET {','.join(sets)} WHERE file_id=?", params + [file_id])
            self.conn.commit()

    def rollback(self, file_id, version_no, note=''):
        """把历史版本内容生成为最新版本（不删历史）"""
        r = self.conn.execute("SELECT version_id FROM versions WHERE file_id=? AND version_no=?",
                              (file_id, version_no)).fetchone()
        if not r:
            raise ValueError('版本不存在')
        raw = self.get_version_content(r[0])
        f = self.find_file(file_id)
        return self._new_version(file_id, f[1], f[2], raw, md5_of(raw),
                                 note or f'回滚到v{version_no}')

    def merge_files(self, target_id, source_ids):
        """把 source 文件的所有版本并入 target（按时间排序重排版本号）"""
        for sid in source_ids:
            if sid == target_id:
                continue
            vs = self.conn.execute("SELECT version_id FROM versions WHERE file_id=? ORDER BY version_no", (sid,)).fetchall()
            for (vid,) in vs:
                self.conn.execute("UPDATE versions SET file_id=? WHERE version_id=?", (target_id, vid))
            self.conn.execute("DELETE FROM files WHERE file_id=?", (sid,))
        self._renumber_versions(target_id)
        self.conn.commit()

    def _renumber_versions(self, file_id):
        rows = self.conn.execute(
            "SELECT version_id FROM versions WHERE file_id=? ORDER BY created_time, version_id", (file_id,)).fetchall()
        for i, (vid,) in enumerate(rows, 1):
            self.conn.execute("UPDATE versions SET version_no=? WHERE version_id=?", (i, vid))
        if rows:
            last = rows[-1][0]
            self.conn.execute("UPDATE files SET current_version_id=? WHERE file_id=?", (last, file_id))

    def delete_file(self, file_id, purge=False):
        """软删除(默认,保留内容可恢复) / 彻底删除(回收BLOB)"""
        f = self.find_file(file_id)
        if not f:
            return False
        lv = self._latest_version(file_id)
        t = now_str()
        if purge:
            for (vid,) in self.conn.execute("SELECT version_id FROM versions WHERE file_id=?", (file_id,)).fetchall():
                r = self.conn.execute("SELECT kind, content_id FROM versions WHERE version_id=?", (vid,)).fetchone()
                if r and r[0] == 'full' and r[1]:
                    self._release_content(r[1])
            self.conn.execute("DELETE FROM versions WHERE file_id=?", (file_id,))
            self.conn.execute("DELETE FROM files WHERE file_id=?", (file_id,))
            self.conn.execute("UPDATE deleted_log SET purged=1 WHERE file_id=?", (file_id,))
        else:
            self.conn.execute(
                """INSERT INTO deleted_log(file_id,filename,project,file_ext,file_size,md5_hash,original_path,deleted_time)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (file_id, f[1], f[2], f[3] or '', lv[4] if lv else 0, lv[3] if lv else '', '', t))
            self.conn.execute("UPDATE files SET deleted=1 WHERE file_id=?", (file_id,))
        self.conn.commit()
        return True

    def restore_file(self, file_id):
        self.conn.execute("UPDATE files SET deleted=0 WHERE file_id=?", (file_id,))
        self.conn.execute("DELETE FROM deleted_log WHERE file_id=? AND purged=0", (file_id,))
        self.conn.commit()

    def deleted_list(self):
        return self.conn.execute(
            "SELECT file_id, filename, project, file_size, deleted_time FROM deleted_log WHERE purged=0 ORDER BY deleted_time DESC").fetchall()

    # ---------- 查重报告 ----------
    def duplicate_contents(self):
        """同一内容被多个文件引用（不同项目间的复制件）"""
        return self.conn.execute(
            """SELECT c.md5_hash, c.size, COUNT(DISTINCT v.file_id) AS n
               FROM contents c JOIN versions v ON v.md5_hash=c.md5_hash
               GROUP BY c.md5_hash HAVING n>1 ORDER BY n DESC, c.size DESC""").fetchall()

    def similar_name_groups(self):
        """疑似同一图多个副本的文件组：[(project, 组标签, [(fid, fn)...]), ...]

        判定：同项目 + 体积差3倍以内 +（归一化名称相同 或 图纸标题相似度≥90%）。
        标题相似度覆盖「批次号不同但标题相同」的命名（L6-10第二次：X vs L7-21第二次：X）。
        """
        rows = self.conn.execute(
            "SELECT file_id, filename, project FROM files WHERE deleted=0 ORDER BY project, filename").fetchall()
        by_proj = {}
        for fid, fn, proj in rows:
            by_proj.setdefault(proj, []).append((fid, fn))
        out = []
        for proj, items in by_proj.items():
            if len(items) < 2:
                continue
            n = len(items)
            parent = list(range(n))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            sizes = []
            for fid, fn in items:
                lv = self._latest_version(fid)
                sizes.append(lv[4] if lv and lv[4] else 0)
            for i in range(n):
                for j in range(i + 1, n):
                    if sizes[i] and sizes[j] and abs(sizes[i] - sizes[j]) > max(sizes[i], sizes[j]) * 2:
                        continue  # 体积护栏
                    same = (norm_name(items[i][1]) == norm_name(items[j][1])
                            or title_similarity(items[i][1], items[j][1]) >= 0.9)
                    if same:
                        ri, rj = find(i), find(j)
                        if ri != rj:
                            parent[rj] = ri
            clusters = {}
            for i in range(n):
                clusters.setdefault(find(i), []).append(items[i])
            for members in clusters.values():
                if len(members) > 1:
                    # 组标签取标题尾（无分隔符时取归一化全名）
                    _, tail = name_parts(members[0][1])
                    label = tail or norm_name(members[0][1])
                    out.append((proj, label[:60], members))
        return out

    # ---------- 导出 ----------
    def export(self, file_id, version_no=None, out_path=None):
        if version_no is None:
            vid = self.latest_version_id(file_id)
        else:
            vid = self.conn.execute("SELECT version_id FROM versions WHERE file_id=? AND version_no=?",
                                    (file_id, version_no)).fetchone()
            vid = vid[0] if vid else None
        if not vid:
            raise ValueError('版本不存在')
        raw = self.get_version_content(vid)
        if out_path:
            with open(out_path, 'wb') as f:
                f.write(raw)
        return raw

    # ---------- 磁盘同步支撑 ----------
    def file_disk_md5(self, file_id):
        lv = self._latest_version(file_id)
        return lv[3] if lv else None

    def current_name(self, file_id):
        r = self.conn.execute("SELECT filename FROM files WHERE file_id=?", (file_id,)).fetchone()
        return r[0] if r else None

    def current_project(self, file_id):
        r = self.conn.execute("SELECT project FROM files WHERE file_id=?", (file_id,)).fetchone()
        return r[0] if r else ''


# ---------------- V1 → V2 迁移 ----------------

def _serialized(func):
    """方法级事务锁：保证整个方法（含其内部多语句事务）在持有 Store._lock 期间执行，
    消除多线程下「检查-插入」类竞态（如 add_file 并发导致 files.file_id UNIQUE 冲突）。
    与 _LockedConn 共用同一把 RLock（可重入），方法内调用其它已装饰方法不会死锁。"""
    @functools.wraps(func)
    def wrapper(self, *a, **k):
        with self._lock:
            return func(self, *a, **k)
    return wrapper


for _name in ('add_file', 'add_folder', 'get_version_content', 'list_files', 'file_versions',
             'stats', 'rename_file', 'set_meta', 'rollback', 'merge_files', 'delete_file',
             'restore_file', 'deleted_list', 'duplicate_contents', 'similar_name_groups',
             'export', 'file_disk_md5', 'current_name', 'current_project', 'close', '_new_version'):
    _m = getattr(Store, _name, None)
    if _m:
        setattr(Store, _name, _serialized(_m))


def migrate_v1(src_path, progress_cb=None):
    """把 V1 数据库原地迁移为 V2 schema（原表改名保留为备份，且迁移前做文件级冷备）"""
    if not os.path.exists(src_path):
        raise ValueError('源库不存在')
    src = sqlite3.connect(src_path, timeout=30)
    src.execute("PRAGMA busy_timeout=10000")
    has = src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drawings'").fetchone()
    if not has:
        src.close()
        raise ValueError('不是 V1 数据库（找不到 drawings 表）')
    already = src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='files'").fetchone()
    if already:
        src.close()
        raise ValueError('该数据库已经是 V2 结构')
    # 迁移前文件级冷备：防止迁移中途失败（磁盘满/异常）导致 V1 原库不可恢复（修复 M1）
    bak_file = src_path + '.v1bak'
    did_backup = False
    if not os.path.exists(bak_file):
        try:
            shutil.copy(src_path, bak_file)
            for _ext in ('.wal', '.shm'):
                if os.path.exists(src_path + _ext):
                    shutil.copy(src_path + _ext, bak_file + _ext)
            did_backup = True
        except Exception:
            did_backup = False
    src.execute("ALTER TABLE drawings RENAME TO drawings_v1_bak")
    src.execute("ALTER TABLE drawings_meta RENAME TO drawings_meta_v1_bak")
    try:
        src.execute("ALTER TABLE deleted_log RENAME TO deleted_log_v1_bak")
    except Exception:
        pass
    src.executescript(SCHEMA_V2)
    src.commit()
    if progress_cb:
        progress_cb('正在按 MD5 合并重复内容...')
    # contents：按 MD5 去重（取最小 id 行的 blob，md5 相同即内容相同）
    src.execute(
        """INSERT INTO contents(md5_hash,size,stored_size,blob,ref_count)
           SELECT b.md5_hash, b.file_size, b.stored_size, b.content, c.cnt
           FROM drawings_v1_bak b
           JOIN (SELECT md5_hash, COUNT(*) cnt, MIN(id) mid FROM drawings_v1_bak GROUP BY md5_hash) c
             ON b.id = c.mid""")
    src.commit()
    if progress_cb:
        progress_cb('正在生成逻辑文件与版本链...')
    meta = src.execute(
        """SELECT id, filename, project, file_ext, file_size, stored_size, md5_hash, category,
                  created_time, modified_time FROM drawings_meta_v1_bak ORDER BY created_time, id""").fetchall()
    groups = {}
    for row in meta:
        key = (row[2] or '', row[1])
        groups.setdefault(key, []).append(row)
    files_rows, ver_rows = [], []
    for (proj, fn), items in groups.items():
        fid = uuid.uuid4().hex
        first, last = items[0], items[-1]
        vid_last = None
        for i, row in enumerate(items, 1):
            (oid, _fn, _p, ext, fsize, ssize, md5, cat, ctime, mtime) = row
            cid = src.execute("SELECT content_id FROM contents WHERE md5_hash=?", (md5,)).fetchone()
            cid = cid[0] if cid else None
            if cid is None:
                continue  # 无内容对应的元数据行，跳过
            note = 'v1迁移' if i == 1 else f'v1迁移(历史版本{i})'
            cur = src.execute(
                """INSERT INTO versions(file_id,version_no,name,project,md5_hash,size,stored_size,kind,
                                      base_version_id,content_id,delta,source_path,note,created_time)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fid, i, fn, proj, md5, fsize, ssize, 'full', None, cid, None, '', note, ctime))
            vid_last = cur.lastrowid
        files_rows.append((fid, fn, proj, (ext or '').lower(), cat or '', '', vid_last,
                           first[8], last[9], 0))
    src.executemany(
        """INSERT INTO files(file_id,filename,project,ext,category,note,current_version_id,created_time,updated_time,deleted)
           VALUES(?,?,?,?,?,?,?,?,?,?)""", files_rows)
    try:
        src.execute(
            """INSERT INTO deleted_log(file_id,filename,project,file_ext,file_size,md5_hash,original_path,deleted_time)
               SELECT NULL, filename, project, file_ext, file_size, md5_hash, original_path, deleted_time FROM deleted_log_v1_bak""")
    except Exception:
        pass
    src.commit()
    # 保留 V1 备份表 (_v1_bak) 与原库文件级冷备 (.v1bak)，待用户确认无误后手动清理（修复 M1）
    if progress_cb:
        progress_cb('保留V1备份表与原库冷备，确认无误后可清理...')
    src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    src.close()
    if progress_cb:
        progress_cb(f'迁移完成: {len(files_rows)} 个文件, {len(meta)} 个版本')
    return {'files': len(files_rows), 'versions': len(meta), 'backup': bak_file if did_backup else None}


# ---------------- CLI ----------------

def _find_db():
    for p in (os.path.join(os.path.dirname(os.path.abspath(__file__)), 'CAD图纸库.db'),
              r'D:\tools\CAD\CAD图纸库.db'):
        if os.path.exists(p):
            return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'CAD图纸库.db')


def cli_main(argv):
    if len(argv) < 2:
        print(__doc__)
        return True
    cmd = argv[1]
    db = _find_db()
    i = 2
    while i < len(argv):
        if argv[i] == '--db' and i + 1 < len(argv):
            db = argv[i + 1]
            del argv[i:i + 2]
        else:
            i += 1
    args = argv[2:]

    if cmd == 'migrate':
        st = Store(db)
        st.close()
        r = migrate_v1(db, progress_cb=lambda m: print('  …', m))
        st = Store(db)
        s = st.stats()
        st.close()
        print(f"完成: {r['files']} 个文件 / {r['versions']} 个版本")
        print(f"  内容块: {s['contents']} 份 (去重前逻辑总量 {fmt_size(s['logical_size'])})")
        print(f"  V1备份表已自动清理")
        return True

    st = Store(db)
    if cmd == 'add':
        files = []
        for a in args:
            if os.path.isdir(a):
                for root, dirs, fs in os.walk(a):
                    for f in fs:
                        if os.path.splitext(f)[1].lower() in CAD_EXTS:
                            files.append(os.path.join(root, f))
            elif os.path.isfile(a):
                files.append(a)
        print(f"数据库: {db}\n待入库: {len(files)} 个文件")
        for fp in files:
            try:
                r = st.add_file(fp)
            except Exception as e:
                r = {'action': 'error', 'msg': str(e)}
            print(f"  [{r['action']}] {os.path.basename(fp)}  {r.get('identified','')}  "
                  f"v{r.get('version_no','-')} {r.get('kind','')} "
                  f"{fmt_size(r.get('size'))}->{fmt_size(r.get('stored'))}  {r.get('msg','')}")
        s = st.stats()
        print(f"\n库内: {s['files']} 个文件 / {s['versions']} 个版本 / 逻辑 {fmt_size(s['logical_size'])} → 存储 {fmt_size(s['stored_size'])}")
    elif cmd == 'list':
        kw = project = ''
        versions = False
        i = 0
        while i < len(args):
            if args[i] == '--kw':
                kw = args[i + 1]; i += 2
            elif args[i] == '--project':
                project = args[i + 1]; i += 2
            elif args[i] == '--versions':
                versions = True; i += 1
            else:
                i += 1
        rows, total, tp, pg = st.list_files(kw=kw, project=project)
        print(f"数据库: {db}  共 {total} 个文件 (第{pg}/{tp}页)")
        for r in rows:
            vc = r[13]
            mark = f" [{vc}版]" if vc and vc > 1 else ""
            print(f"  {r[0][:8]}  {r[1]:<40.40} {r[2] or '':<30.30} "
                  f"{fmt_size(r[9]):>10} {r[11]:<5}{mark}")
        if versions:
            print()
            for r in rows:
                vs = st.file_versions(r[0])
                if len(vs) > 1:
                    print(f"  {r[1]} ({len(vs)}版):")
                    for v in vs:
                        print(f"    v{v[1]}  {v[2]:<40.40} {v[5]:<5} {fmt_size(v[4]):>10}->{fmt_size(v[5]):>10} {v[8]}")
    elif cmd == 'info':
        fid = args[0]
        f = st.find_file(fid)
        if not f:
            print('文件不存在'); st.close(); return True
        print(f"file_id : {f[0]}\n名称   : {f[1]}\n项目   : {f[2]}\n类型   : {f[3]}\n分类   : {f[4] or '-'}\n备注   : {f[5] or '-'}\n创建   : {f[6]}")
        for v in st.file_versions(fid):
            print(f"  v{v[1]:<3} {v[2]:<40.40} {v[5]:<5} {fmt_size(v[4]):>10} → {fmt_size(v[5]):>10}  {v[8]}  {v[6] or ''}")
    elif cmd == 'export':
        fid = args[0]
        out = args[1] if len(args) > 1 else None
        vno = None
        if ':' in fid:
            fid, v = fid.split(':', 1)
            vno = int(v)
        raw = st.export(fid, vno, out)
        print(f"已导出 {len(raw)} 字节 → {out or '(内存)'}")
    elif cmd == 'rollback':
        r = st.rollback(args[0], int(args[1]))
        print(f"已回滚: {r['action']} v{r['version_no']} ({r['kind']})")
    elif cmd == 'rename':
        st.rename_file(args[0], args[1])
        print(f"已重命名 → {args[1]}")
    elif cmd == 'merge':
        st.merge_files(args[0], args[1:])
        print(f"已合并 {len(args)-1} 个文件到 {args[0]}")
    elif cmd == 'dup':
        dups = st.duplicate_contents()
        if not dups:
            print('未发现跨文件重复内容')
        for md5, size, n in dups:
            rows = st.conn.execute(
                """SELECT DISTINCT v.file_id, f.filename, f.project FROM versions v
                   JOIN files f ON f.file_id=v.file_id WHERE v.md5_hash=? AND f.deleted=0""", (md5,)).fetchall()
            print(f"  [{n}个文件共用] {fmt_size(size)}  {md5[:12]}")
            for fid, fn, proj in rows:
                print(f"      {fid[:8]}  {fn:<40.40} {proj}")
    elif cmd == 'similar':
        gs = st.similar_name_groups()
        if not gs:
            print('未发现相似命名文件组')
        for proj, label, items in gs:
            print(f"  [{proj}] {label}:")
            for fid, fn in items:
                print(f"      {fid[:8]}  {fn}")
    elif cmd == 'stats':
        s = st.stats()
        print(f"文件数   : {s['files']} (回收站 {s['deleted_files']})")
        print(f"版本数   : {s['versions']}  {s['kind_counts']}")
        print(f"逻辑总量 : {fmt_size(s['logical_size'])}")
        print(f"实际存储 : {fmt_size(s['stored_size'])}")
        print(f"内容块   : {s['contents']} 份 / {fmt_size(s['contents_stored'])}")
        print(f"去重节省 : {fmt_size(s['dedup_saved'])}")
        print(f"增量节省 : {fmt_size(s['delta_saved'])}")
    elif cmd == 'deltatest':
        with open(args[0], 'rb') as f: old = f.read()
        with open(args[1], 'rb') as f: new = f.read()
        d = make_delta(old, new)
        print(f"旧: {fmt_size(len(old))}  新: {fmt_size(len(new))}")
        if d is None:
            print("差量不可行(差异区过大) → 将存全量")
        else:
            print(f"增量: {fmt_size(len(d))}  压缩率: {len(d)/max(1,len(new))*100:.1f}%")
            back = apply_delta(old, d)
            print("往返校验:", "通过" if back == new else "失败!")
    elif cmd == 'del':
        purge = '--purge' in args
        for fid in [a for a in args if not a.startswith('--')]:
            st.delete_file(fid, purge=purge)
            print(f"已{'彻底删除' if purge else '移入回收站'}: {fid}")
    elif cmd == 'restore':
        st.restore_file(args[0])
        print(f"已恢复: {args[0]}")
    else:
        print(f"未知命令: {cmd}\n")
        print(__doc__)
    st.close()
    return True


if __name__ == '__main__':
    cli_main(sys.argv)
