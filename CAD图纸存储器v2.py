# -*- coding: utf-8 -*-
"""
CAD图纸存储器 V2 - tkinter + SQLite 版本存储版
=============================================
基于 cad_core 存储引擎：
  * 文件单一性：一个 GUID = 一张图，改名/修改都不分裂身份
  * 版本链：每次修改一个版本，只存增量(CDD2差量) + 当时名称，可回滚任意版本
  * 内容去重：同一份内容(MD5)全库只存一份
  * 软删除：删除进回收站保留内容，可恢复

拖拽文件/文件夹 → 自动身份识别 → 版本化入库 → 浏览/搜索/打开/导出/回滚
"""
import sys, os, sqlite3, hashlib, time, threading, queue
from datetime import datetime
from collections import namedtuple
from enum import Enum
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

MatchResult = namedtuple("MatchResult", ["status", "drive", "disk_path"])

class MatchStatus(Enum):
    CONFIGURED_VALID = 1
    SMART_MATCHED = 2
    NO_MATCH = 3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cad_core import (Store, CAD_EXTS, fmt_size, now_str, md5_of, norm_name,
                      project_of, migrate_v1)

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:
    HAS_DND = False

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:
    import pystray
    HAS_TRAY = True
except Exception:
    HAS_TRAY = False

PAGE_SIZE = 100

EXPAND_ARROW_COLLAPSED = "▶"
EXPAND_ARROW_EXPANDED = "▼"
PANEL_WIDTH = 420
PANEL_MAX_HEIGHT = 480
PANEL_ROW_HEIGHT = 28
SOURCE_SUBROW = "版本子行"
SOURCE_PICKER = "选择面板"
SOURCE_HISTORY = "历史窗口"
ACTION_OPEN = "open"
ACTION_EXPORT = "export"
ACTION_ROLLBACK = "rollback"
_SUB_PREFIX = "__SUB__"


class VersionChainFingerprint:
    __slots__ = ("version_count", "max_version_no")

    def __init__(self, version_count, max_version_no):
        self.version_count = version_count
        self.max_version_no = max_version_no

    @classmethod
    def from_versions(cls, versions):
        if not versions:
            return cls(0, 0)
        return cls(len(versions), max(v[1] for v in versions))

    def matches(self, other):
        return (self.version_count == other.version_count
                and self.max_version_no == other.max_version_no)


class ExpandedState:
    __slots__ = ("parent_iid", "sub_iids", "fingerprint", "stale", "fid", "fname")

    def __init__(self, parent_iid, fid, fname, fingerprint):
        self.parent_iid = parent_iid
        self.fid = fid
        self.fname = fname
        self.sub_iids = []
        self.fingerprint = fingerprint
        self.stale = False


class VersionSubRowManager:
    def __init__(self, app, tbl):
        self.app = app
        self.tbl = tbl
        self.expanded = {}

    def is_expanded(self, iid):
        return iid in self.expanded

    def clear_all(self):
        for state in self.expanded.values():
            for sid in state.sub_iids:
                try:
                    self.tbl.delete(sid)
                except Exception:
                    pass
        self.expanded.clear()

    def _is_file_row(self, iid):
        if not iid:
            return False
        try:
            did = self.tbl.set(iid, "id")
        except Exception:
            return False
        if not did or did.startswith("__DIR__") or did.startswith(_SUB_PREFIX):
            return False
        return True

    def toggle(self, iid, col, x_in_cell):
        if col != "ver" or not self._is_file_row(iid):
            return
        try:
            ver_text = self.tbl.set(iid, "ver")
        except Exception:
            return
        if EXPAND_ARROW_COLLAPSED not in ver_text and EXPAND_ARROW_EXPANDED not in ver_text:
            return
        if iid in self.expanded:
            self._collapse(iid)
        else:
            self._expand(iid)

    def _expand(self, iid):
        fid = self.app._fid_of(iid)
        if not fid:
            return
        f = self.app.st.find_file(fid)
        if not f:
            return
        fname = f[1]
        try:
            versions = self.app.st.file_versions(fid)
        except Exception:
            self.app.lbl_status.config(text="版本信息加载失败")
            return
        if not versions:
            return
        fingerprint = VersionChainFingerprint.from_versions(versions)
        state = ExpandedState(iid, fid, fname, fingerprint)
        sub_iids = self._render_subrows(iid, versions)
        state.sub_iids = sub_iids
        self.expanded[iid] = state
        try:
            self.tbl.item(iid, open=True)
            vcount = len(versions)
            self.tbl.set(iid, "ver", f"{EXPAND_ARROW_EXPANDED} {vcount}版")
        except Exception:
            pass

    def _render_subrows(self, iid, versions):
        sub_iids = []
        sorted_versions = sorted(versions, key=lambda v: v[1], reverse=True)
        for v in sorted_versions:
            vno, vname, _vhint, vnote, vsize, vstored, vkind, _vbid, vtime = v[:9]
            sub_id = f"{_SUB_PREFIX}{iid}__v{vno}"
            values = (
                sub_id, f"  v{vno}  {vname}", fmt_size(vsize), fmt_size(vstored),
                "", ('增量' if vkind == 'delta' else '全量'),
                "", "", "", "", vtime or '', vnote or '')
            tags = ["subrow"]
            if vkind == 'delta':
                tags.append("subrow_delta")
            try:
                self.tbl.insert(iid, tk.END, iid=sub_id, values=values, tags=tags)
                sub_iids.append(sub_id)
            except Exception:
                pass
        return sub_iids

    def _collapse(self, iid):
        state = self.expanded.get(iid)
        if not state:
            return
        for sid in state.sub_iids:
            try:
                self.tbl.delete(sid)
            except Exception:
                pass
        try:
            vcount = state.fingerprint.version_count
            self.tbl.set(iid, "ver", f"{EXPAND_ARROW_COLLAPSED} {vcount}版")
        except Exception:
            pass
        del self.expanded[iid]

    def act_on_subrow(self, sub_iid, action):
        parent_iid = None
        vno = None
        for pid, state in self.expanded.items():
            if sub_iid in state.sub_iids:
                parent_iid = pid
                break
        if parent_iid is None:
            return
        state = self.expanded[parent_iid]
        try:
            vno = int(sub_iid.rsplit("__v", 1)[1])
        except Exception:
            return
        if state.stale:
            self._refresh_subrows(parent_iid)
            self.app.lbl_status.config(text="该版本信息已过期，已刷新，请重新选择")
            return
        fid = state.fid
        fname = state.fname
        if action == ACTION_OPEN:
            self.app._open_version(fid, vno, fname, source=SOURCE_SUBROW)
        elif action == ACTION_EXPORT:
            self.app._export_version(fid, vno, fname, source=SOURCE_SUBROW)
        elif action == ACTION_ROLLBACK:
            def _on_done(ok):
                if ok:
                    self._collapse(parent_iid)
            self.app._rollback_version(fid, vno, fname, source=SOURCE_SUBROW, on_done=_on_done)

    def _refresh_subrows(self, iid):
        state = self.expanded.get(iid)
        if not state:
            return
        for sid in state.sub_iids:
            try:
                self.tbl.delete(sid)
            except Exception:
                pass
        try:
            versions = self.app.st.file_versions(state.fid)
        except Exception:
            return
        new_sub_iids = self._render_subrows(iid, versions)
        state.sub_iids = new_sub_iids
        state.fingerprint = VersionChainFingerprint.from_versions(versions)
        state.stale = False

    def check_stale(self, iid):
        state = self.expanded.get(iid)
        if not state or state.stale:
            return
        try:
            versions = self.app.st.file_versions(state.fid)
        except Exception:
            return
        current_fp = VersionChainFingerprint.from_versions(versions)
        if not state.fingerprint.matches(current_fp):
            state.stale = True
            for sid in state.sub_iids:
                try:
                    self.tbl.item(sid, tags=(self.tbl.item(sid, "tags") + ("subrow_stale",)))
                except Exception:
                    pass
            self.app.lbl_status.config(text="版本信息已更新，请重新展开")


class VersionPickerPopup(tk.Toplevel):
    def __init__(self, master, fid, fname, versions, on_action):
        super().__init__(master)
        self.fid = fid
        self.fname = fname
        self.on_action = on_action
        self.selected_vno = None
        self.title(f"选择版本 - {fname}")
        height = max(min(140 + len(versions) * PANEL_ROW_HEIGHT, PANEL_MAX_HEIGHT), 300)
        self.geometry(f"{PANEL_WIDTH}x{height}")
        self.minsize(PANEL_WIDTH, 300)
        self.transient(master)
        ttk.Label(self, text=f"📜 {fname}  ({len(versions)} 个版本)", style="Title.TLabel").pack(
            padx=10, pady=(8, 4), anchor=tk.W)
        tf = ttk.Frame(self)
        tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        cols = ("no", "name", "time", "kind")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for c, t in zip(cols, ["版本", "当时名称", "时间", "方式"]):
            self.tree.heading(c, text=t)
        self.tree.column("no", width=50, anchor=tk.CENTER)
        self.tree.column("name", width=200)
        self.tree.column("time", width=120)
        self.tree.column("kind", width=50, anchor=tk.CENTER)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.tag_configure("delta", foreground="#059669")
        current_iid = None
        for v in versions:
            vno, vname, vtime, vkind, is_current = v
            item_iid = self.tree.insert("", tk.END, values=(
                f"v{vno}", vname, vtime or '', '增量' if vkind == 'delta' else '全量'),
                tags=("delta",) if vkind == 'delta' else ())
            if is_current:
                current_iid = item_iid
                self.selected_vno = vno
        if current_iid:
            self.tree.selection_set(current_iid)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda e: self._do_action(ACTION_OPEN))
        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=10, pady=(4, 10))
        ttk.Button(btns, text="▶ 打开", command=lambda: self._do_action(ACTION_OPEN)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="📤 导出", command=lambda: self._do_action(ACTION_EXPORT)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="⏪ 回滚", style="Warning.TButton",
                   command=lambda: self._do_action(ACTION_ROLLBACK)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="✕ 关闭", command=self.destroy).pack(side=tk.LEFT, padx=8)
        self.update_idletasks()
        x = master.winfo_x() + 80
        y = master.winfo_y() + 80
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = min(x, sw - self.winfo_width() - 10)
        y = min(y, sh - self.winfo_height() - 10)
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.grab_set()

    def _on_select(self, event):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            self.selected_vno = int(str(self.tree.item(sel[0], "values")[0])[1:])
        except Exception:
            pass

    def _do_action(self, action):
        if self.selected_vno is None:
            messagebox.showwarning("提示", "请先选择一个版本")
            return
        self.on_action(action, self.selected_vno)
        if action in (ACTION_OPEN, ACTION_EXPORT):
            pass
        elif action == ACTION_ROLLBACK:
            self.destroy()


def get_app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_default_db():
    cfg_path = os.path.join(get_app_dir(), "app_config.json")
    try:
        import json
        with open(cfg_path, 'r', encoding='utf-8') as f:
            cfg = json.load(f)
            if cfg.get("db_path") and os.path.exists(cfg["db_path"]):
                return cfg["db_path"]
    except Exception:
        pass
    return os.path.join(get_app_dir(), "CAD图纸库.db")


def save_db_path(db_path):
    cfg_path = os.path.join(get_app_dir(), "app_config.json")
    try:
        import json
        cfg = {}
        try:
            with open(cfg_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
        except Exception:
            pass
        cfg["db_path"] = db_path
        with open(cfg_path, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False)
    except Exception:
        pass


def _read_app_config():
    cfg_path = os.path.join(get_app_dir(), "app_config.json")
    try:
        import json
        with open(cfg_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _write_app_config(cfg):
    cfg_path = os.path.join(get_app_dir(), "app_config.json")
    import json
    backup = None
    try:
        if os.path.exists(cfg_path):
            with open(cfg_path, 'r', encoding='utf-8') as f:
                backup = f.read()
        with open(cfg_path, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False)
        return True
    except Exception:
        if backup is not None:
            try:
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    f.write(backup)
            except Exception:
                pass
        return False


def load_default():
    cfg = _read_app_config()
    md = cfg.get('merge_default')
    if not md or not isinstance(md, dict):
        return None
    if not md.get('is_active', False):
        return None
    return {
        'action': md.get('action'),
        'set_time': md.get('set_time'),
        'is_active': md.get('is_active', False),
        'auto_count': md.get('auto_count', 0),
    }


def set_default(action):
    if action not in ('new-version', 'new-file', 'skip'):
        return False
    cfg = _read_app_config()
    cfg['merge_default'] = {
        'action': action,
        'set_time': datetime.now().isoformat(),
        'is_active': True,
        'auto_count': 0,
    }
    return _write_app_config(cfg)


def clear_default():
    cfg = _read_app_config()
    md = cfg.get('merge_default')
    if not md or not md.get('is_active', False):
        return True, None
    archived = {
        'action': md.get('action'),
        'set_time': md.get('set_time'),
        'reset_time': datetime.now().isoformat(),
        'reset_count': md.get('auto_count', 0),
    }
    archives = cfg.get('merge_default_archives', [])
    archives.append(archived)
    cfg['merge_default_archives'] = archives
    md['is_active'] = False
    cfg['merge_default'] = md
    ok = _write_app_config(cfg)
    return ok, archived


def increment_count():
    cfg = _read_app_config()
    md = cfg.get('merge_default')
    if not md or not md.get('is_active', False):
        return False
    md['auto_count'] = md.get('auto_count', 0) + 1
    cfg['merge_default'] = md
    return _write_app_config(cfg)


def read_archives():
    cfg = _read_app_config()
    archives = cfg.get('merge_default_archives', [])
    if not isinstance(archives, list):
        return []
    return archives


def log_merge_decision(source, action, filename):
    try:
        log_path = os.path.join(get_app_dir(), "merge_default_decisions.log")
        import json
        entry = {
            'source': source,
            'action': action,
            'time': datetime.now().isoformat(),
            'file': filename,
        }
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except Exception:
        pass


class MergeConfirmDialog(tk.Toplevel):
    def __init__(self, parent, filename, candidates, multi=False):
        super().__init__(parent)
        self.title("相似文件确认")
        self.transient(parent)
        self.minsize(460, 260)
        self._result = ('skip', False)
        self._set_as_default = tk.BooleanVar(value=False)

        if multi:
            msg = f"「{filename}」与以下多个已入库文件相似，它是哪个的修改版？\n\n"
            for i, c in enumerate(candidates[:8], 1):
                why = c[2] if len(c) > 2 else '名称相似'
                msg += f"  {i}. {c[1]}（{why}）\n"
            msg += "\n请选择操作："
        else:
            name0 = candidates[0][1]
            why = candidates[0][2] if len(candidates[0]) > 2 else '名称相似'
            msg = f"「{filename}」\n\n与已入库文件「{name0}」疑似同一张图（{why}）。"

        lbl = ttk.Label(self, text=msg, justify=tk.LEFT, padding=12)
        lbl.pack(fill=tk.X)

        btn_frame = ttk.Frame(self, padding=8)
        btn_frame.pack(fill=tk.X)

        ttk.Button(btn_frame, text="合并为新版本",
                   command=lambda: self._choose('new-version')).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_frame, text="作为新文件",
                   command=lambda: self._choose('new-file')).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_frame, text="跳过",
                   command=lambda: self._choose('skip')).pack(side=tk.LEFT, padx=4)

        chk_frame = ttk.Frame(self, padding=(8, 0, 8, 8))
        chk_frame.pack(fill=tk.X)
        ttk.Checkbutton(chk_frame, text="同时设为后续默认",
                        variable=self._set_as_default).pack(anchor=tk.W)

        self.update_idletasks()
        w = max(self.winfo_reqwidth(), 480)
        h = max(self.winfo_reqheight(), 280)
        self.geometry(f"{w}x{h}")
        px = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.geometry(f"+{max(px, 0)}+{max(py, 0)}")
        self.grab_set()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _choose(self, action):
        self._result = (action, self._set_as_default.get())
        self.destroy()

    def _on_close(self):
        self._result = ('skip', False)
        self.destroy()

    @property
    def result(self):
        return self._result


def is_v1_db(path):
    try:
        c = sqlite3.connect(path, timeout=10)
        has_v1 = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drawings'").fetchone()
        has_v2 = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='files'").fetchone()
        c.close()
        return bool(has_v1) and not has_v2
    except Exception:
        return False


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("CAD图纸存储器 V2")
        self.root.geometry("1180x800")
        self.root.minsize(960, 620)
        self.dbpath = get_default_db()
        self.st = None
        self.page = 0
        self.total_pages = 1
        self.search_after_id = None
        self.refresh_after_id = None
        self.opened_files = {}
        self._match_cache = {}
        self._popup_win = None
        self._modified_notified = False
        self.watch_after_id = None
        self.proj_filter_path = ""
        self.proj_filter_prefix = False
        self.proj_filter_mode = "none"
        self.all_projects = []
        self._refresh_id = 0
        self.setup_style()
        self.setup_ui()
        self.mgr = VersionSubRowManager(self, self.tbl)
        self.root.update()
        self.open_db()
        self._auto_setup_sync_paths()
        self.update_db_status()
        self._update_default_status()
        self.tray_icon = None
        self._quitting = False
        if HAS_TRAY:
            self.setup_tray()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close_window)

    # ---------------- 托盘 ----------------
    def setup_tray(self):
        img = Image.new('RGBA', (64, 64), (37, 99, 235, 255))
        d = ImageDraw.Draw(img)
        d.rectangle([14, 10, 50, 54], fill='white', outline='#1D4ED8', width=2)
        d.rectangle([20, 16, 44, 26], fill='#2563EB')
        d.line([20, 32, 44, 32], fill='#2563EB', width=2)
        d.line([20, 38, 38, 38], fill='#2563EB', width=2)
        d.line([20, 44, 42, 44], fill='#2563EB', width=2)
        menu = pystray.Menu(
            pystray.MenuItem("显示窗口", self.tray_show, default=True),
            pystray.MenuItem("更新回库", self.tray_update_db),
            pystray.MenuItem("同步文件夹", self.tray_sync),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self.tray_quit),
        )
        self.tray_icon = pystray.Icon("CAD存储器V2", img, "CAD图纸存储器 V2", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def on_close_window(self):
        if HAS_TRAY and self.tray_icon:
            self.root.withdraw()
            self.tray_icon.notify("窗口已隐藏到托盘，右键退出", "CAD图纸存储器 V2")
        else:
            self.do_quit()

    def tray_show(self, icon=None, item=None):
        self.root.after(0, lambda: (self.root.deiconify(), self.root.lift(), self.root.focus_force()))

    def tray_update_db(self, icon=None, item=None):
        self.root.after(0, self.update_back_to_db)

    def tray_sync(self, icon=None, item=None):
        self.root.after(0, self.show_sync_dialog)

    def tray_quit(self, icon=None, item=None):
        self.root.after(0, self.do_quit)

    def do_quit(self):
        self._quitting = True
        if self.opened_files:
            names = ", ".join(os.path.basename(f) for f in self.opened_files.keys())
            if messagebox.askyesno("未回库修改", f"以下文件已修改未回库:\n{names}\n\n是否现在更新回库？\n(是=更新后退出, 否=直接退出)"):
                self.update_back_to_db()
        tmpdir = os.path.join(os.environ.get("TEMP", "."), "CAD存储器V2_运行")
        try:
            for fn in os.listdir(tmpdir):
                fp = os.path.join(tmpdir, fn)
                if os.path.isfile(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
        except Exception:
            pass
        if self.tray_icon:
            self.tray_icon.stop()
        if self.watch_after_id:
            try:
                self.root.after_cancel(self.watch_after_id)
            except Exception:
                pass
        if self.st:
            self.st.close()
        self.root.destroy()

    # ---------------- 样式（与 V1 一致） ----------------
    def setup_style(self):
        self.colors = {
            "bg": "#EEF2F7", "card": "#FFFFFF", "border": "#CBD5E1",
            "primary": "#2563EB", "primary_dark": "#1D4ED8",
            "primary_light": "#DBEAFE", "accent": "#3B82F6",
            "success": "#10B981", "success_dark": "#059669",
            "danger": "#EF4444", "danger_dark": "#DC2626",
            "warning": "#F59E0B", "warning_dark": "#D97706",
            "text": "#1E293B", "text_light": "#64748B",
            "alt_row": "#F1F5F9", "hover": "#EFF6FF",
            "header": "#1E293B", "header_text": "#F8FAFC",
        }
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure(".", font=("Microsoft YaHei", 9), background=self.colors["bg"],
                    foreground=self.colors["text"], bordercolor=self.colors["border"],
                    lightcolor=self.colors["border"], darkcolor=self.colors["border"])
        s.configure("TFrame", background=self.colors["bg"])
        s.configure("Card.TFrame", background=self.colors["card"], relief="solid", borderwidth=1)
        s.configure("TLabel", background=self.colors["bg"], foreground=self.colors["text"])
        s.configure("Card.TLabel", background=self.colors["card"], foreground=self.colors["text"])
        s.configure("Title.TLabel", font=("Microsoft YaHei", 12, "bold"), foreground=self.colors["primary"])
        s.configure("Section.TLabel", font=("Microsoft YaHei", 10, "bold"), foreground=self.colors["text"])
        s.configure("Muted.TLabel", foreground=self.colors["text_light"])
        s.configure("Status.TLabel", background=self.colors["primary_light"], foreground=self.colors["primary_dark"],
                    padding=(10, 6), font=("Microsoft YaHei", 9))
        s.configure("Header.TLabel", background=self.colors["header"], foreground=self.colors["header_text"],
                    font=("Microsoft YaHei", 10, "bold"), padding=(12, 7))
        s.configure("TButton", padding=(9, 5), font=("Microsoft YaHei", 9),
                    background="#FFFFFF", foreground=self.colors["text"],
                    bordercolor=self.colors["border"], relief="flat")
        s.map("TButton",
              background=[("active", self.colors["hover"]), ("pressed", "#E2E8F0"), ("disabled", "#F1F5F9")],
              bordercolor=[("active", self.colors["primary"]), ("pressed", self.colors["primary_dark"])],
              foreground=[("disabled", "#94A3B8")])
        s.configure("Primary.TButton", background=self.colors["primary"], foreground="white",
                    padding=(12, 6), font=("Microsoft YaHei", 9, "bold"), bordercolor=self.colors["primary"])
        s.map("Primary.TButton",
              background=[("active", self.colors["primary_dark"]), ("pressed", "#1E40AF")],
              bordercolor=[("active", self.colors["primary_dark"])])
        s.configure("Success.TButton", background=self.colors["success"], foreground="white",
                    padding=(12, 6), font=("Microsoft YaHei", 9, "bold"), bordercolor=self.colors["success"])
        s.map("Success.TButton",
              background=[("active", self.colors["success_dark"]), ("pressed", "#047857")],
              bordercolor=[("active", self.colors["success_dark"])])
        s.configure("Danger.TButton", background=self.colors["danger"], foreground="white",
                    padding=(12, 6), font=("Microsoft YaHei", 9, "bold"), bordercolor=self.colors["danger"])
        s.map("Danger.TButton",
              background=[("active", self.colors["danger_dark"]), ("pressed", "#B91C1B")],
              bordercolor=[("active", self.colors["danger_dark"])])
        s.configure("Warning.TButton", background=self.colors["warning"], foreground="white",
                    padding=(12, 6), font=("Microsoft YaHei", 9, "bold"), bordercolor=self.colors["warning"])
        s.map("Warning.TButton",
              background=[("active", self.colors["warning_dark"]), ("pressed", "#B45309")],
              bordercolor=[("active", self.colors["warning_dark"])])
        s.configure("TEntry", fieldbackground="white", bordercolor=self.colors["border"],
                    padding=4, insertcolor=self.colors["primary"])
        s.map("TEntry", bordercolor=[("focus", self.colors["primary"])],
              lightcolor=[("focus", self.colors["primary"])])
        s.configure("TCombobox", fieldbackground="white", background="white",
                    bordercolor=self.colors["border"], padding=4,
                    arrowcolor=self.colors["primary"])
        s.map("TCombobox", bordercolor=[("focus", self.colors["primary"])],
              lightcolor=[("focus", self.colors["primary"])],
              fieldbackground=[("readonly", "white")])
        s.configure("Treeview", background="white", fieldbackground="white",
                    foreground=self.colors["text"], bordercolor=self.colors["border"],
                    rowheight=28, font=("Microsoft YaHei", 9))
        s.configure("Treeview.Heading", background=self.colors["primary"],
                    foreground="white", font=("Microsoft YaHei", 9, "bold"),
                    relief="flat", padding=(8, 6))
        s.map("Treeview.Heading", background=[("active", self.colors["primary_dark"])])
        s.map("Treeview",
              background=[("selected", self.colors["primary_light"])],
              foreground=[("selected", self.colors["primary_dark"])])
        s.configure("TNotebook", background=self.colors["bg"], bordercolor=self.colors["border"],
                    tabmargins=(4, 4, 4, 0))
        s.configure("TNotebook.Tab", padding=(18, 8), font=("Microsoft YaHei", 10),
                    background="#E2E8F0", foreground=self.colors["text_light"],
                    bordercolor=self.colors["border"])
        s.map("TNotebook.Tab",
              background=[("selected", self.colors["card"])],
              foreground=[("selected", self.colors["primary"])])
        s.configure("Vertical.TScrollbar", background="#CBD5E1", troughcolor="#EEF2F7",
                    bordercolor="#EEF2F7", arrowcolor=self.colors["primary"], relief="flat")
        s.map("Vertical.TScrollbar",
              background=[("active", self.colors["primary_light"]), ("pressed", self.colors["primary"])])
        s.configure("Horizontal.TScrollbar", background="#CBD5E1", troughcolor="#EEF2F7",
                    bordercolor="#EEF2F7", arrowcolor=self.colors["primary"], relief="flat")
        try:
            self.root.configure(bg=self.colors["bg"])
            self.root.option_add("*Font", ("Microsoft YaHei", 9))
        except Exception:
            pass

    # ---------------- 数据库打开 / 迁移 ----------------
    def open_db(self):
        if self.st:
            try:
                self.st.close()
            except Exception:
                pass
            self.st = None
        db_exists = os.path.exists(self.dbpath)
        for attempt in range(3):
            try:
                if db_exists and is_v1_db(self.dbpath):
                    if not self._offer_migrate():
                        return
                    db_exists = os.path.exists(self.dbpath)
                self.st = Store(self.dbpath)
                save_db_path(self.dbpath)
                self._maybe_v2_migrate_hint()
                return
            except sqlite3.OperationalError as e:
                if "locked" in str(e) and attempt < 2:
                    lbl = getattr(self, 'lbl_status', None)
                    if lbl:
                        lbl.config(text=f"数据库被占用，重试中({attempt+1}/3)...")
                        self.root.update()
                    time.sleep(2)
                    continue
                lbl = getattr(self, 'lbl_status', None)
                if lbl:
                    lbl.config(text=f"数据库错误: {e}")
                messagebox.showerror("数据库错误", f"无法打开数据库:\n{self.dbpath}\n\n错误: {e}")
                return
            except Exception as e:
                messagebox.showerror("数据库错误", f"打开数据库出错:\n{e}")
                return

    def _offer_migrate(self):
        """检测到 V1 数据库，引导迁移"""
        r = messagebox.askyesnocancel("发现旧版数据库",
            f"检测到 V1 格式数据库:\n{self.dbpath}\n\n"
            "V2 使用新的存储结构（文件单一性 + 版本链 + 增量存储）。\n\n"
            "是否现在迁移？\n"
            "  是 = 立即迁移（原表改名保留为备份，数据不丢）\n"
            "  否 = 直接以 V2 结构打开（V1 数据表将被忽略，建议先迁移）\n"
            "  取消 = 不打开")
        if r is None:
            return False
        if not r:
            # 用户选择跳过迁移：把 V1 表改名避免冲突？不——直接建 V2 表，
            # V1 的 drawings 表保留但不再使用。为避免 files/drawings 共存混乱，
            # 仍然执行"仅建 V2 结构"：V1 表保持原名即可（V2 不用它们）。
            try:
                self.st = Store(self.dbpath)
                save_db_path(self.dbpath)
            except Exception as e:
                messagebox.showerror("打开失败", str(e))
                return False
            return False
        # 执行迁移
        self.lbl_status.config(text="正在迁移 V1 数据库，请稍候（大库可能需要数分钟）...")
        self.root.update()
        try:
            if self.st:
                self.st.close()
                self.st = None
            migrate_v1(self.dbpath, progress_cb=None)
            self.st = Store(self.dbpath)
            save_db_path(self.dbpath)
            s = self.st.stats()
            messagebox.showinfo("迁移完成",
                f"已迁移为 V2 结构：\n\n"
                f"  文件数: {s['files']}\n"
                f"  版本数: {s['versions']}\n"
                f"  内容块: {s['contents']} 份（按 MD5 去重）\n\n"
                f"原 V1 表已备份为 drawings_v1_bak / drawings_meta_v1_bak，\n"
                f"确认无误后可运行 VACUUM 后删除备份表。")
            self.lbl_status.config(text="✅ V1 数据库迁移完成")
            return True
        except Exception as e:
            messagebox.showerror("迁移失败", f"{e}\n\n将尝试直接以 V2 结构打开。")
            try:
                self.st = Store(self.dbpath)
                return True
            except Exception:
                return False

    def _maybe_v2_migrate_hint(self):
        pass

    def _auto_setup_sync_paths(self):
        if not self.st:
            return
        cfg = self._load_sync_config()
        root_dir = cfg.get("root_dir", "").rstrip("\\/")
        sync_dir = cfg.get("sync_dir", "").rstrip("\\/")
        need_root = (not root_dir) or (not os.path.isdir(root_dir))
        if not need_root and sync_dir and os.path.isdir(sync_dir):
            return
        if need_root:
            projs = self.st.conn.execute(
                "SELECT DISTINCT project FROM files WHERE project IS NOT NULL AND project != '' LIMIT 20").fetchall()
            auto = None
            for p in projs:
                auto = self._auto_find_root_dir(p[0])
                if auto:
                    break
            if auto:
                root_dir = auto
                cfg["root_dir"] = auto
                if not sync_dir or not os.path.isdir(sync_dir):
                    cfg["sync_dir"] = auto
                self._save_sync_config(cfg)
                self._invalidate_cache()
                if hasattr(self, 'lbl_status'):
                    self.lbl_status.config(text=f"✅ 自动匹配同步路径: {auto}")
        elif not sync_dir or not os.path.isdir(sync_dir):
            cfg["sync_dir"] = root_dir
            self._save_sync_config(cfg)
            self._invalidate_cache()

    def _set_window_icon(self):
        if not HAS_PIL:
            return
        try:
            img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([2, 2, 61, 61], radius=14, fill='#2563EB')
            d.rounded_rectangle([16, 12, 48, 52], radius=3, fill='white')
            d.rounded_rectangle([16, 12, 48, 24], radius=3, fill='#3B82F6')
            d.line([22, 32, 42, 32], fill='#2563EB', width=2)
            d.line([22, 38, 40, 38], fill='#2563EB', width=2)
            d.line([22, 44, 36, 44], fill='#2563EB', width=2)
            self._icon_img = ImageTk.PhotoImage(img)
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass

    # ---------------- 主界面 ----------------
    def setup_ui(self):
        tk.Frame(self.root, bg=self.colors["primary"], height=3).pack(fill=tk.X)
        self._set_window_icon()
        top = ttk.Frame(self.root)
        top.pack(fill=tk.X)
        ttk.Label(top, text="  CAD图纸存储器 V2  ", style="Header.TLabel").pack(side=tk.LEFT, fill=tk.Y)
        ttk.Label(top, text="数据库:", style="Header.TLabel").pack(side=tk.LEFT)
        self.var_db = tk.StringVar(value=self.dbpath)
        db_entry = ttk.Entry(top, textvariable=self.var_db, font=("Microsoft YaHei", 9))
        db_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, pady=6)
        ttk.Button(top, text="浏览", command=self.browse_db).pack(side=tk.LEFT, padx=(0, 4), pady=6)
        ttk.Button(top, text="新建", command=self.new_db).pack(side=tk.LEFT, padx=(0, 8), pady=6)

        self.lbl_db = ttk.Label(self.root, text="", style="Status.TLabel")
        self.lbl_db.pack(fill=tk.X, padx=8, pady=(6, 2))

        nb = ttk.Notebook(self.root)
        nb.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.tab_add = ttk.Frame(nb)
        self.tab_manage = ttk.Frame(nb)
        nb.add(self.tab_add, text="  添加图纸  ")
        nb.add(self.tab_manage, text="  浏览管理  ")
        self.setup_add()
        self.setup_manage()
        nb.bind("<<NotebookTabChanged>>", lambda e: self.schedule_refresh())

        self.lbl_status = ttk.Label(self.root, text="✅ 就绪", style="Status.TLabel")
        self.lbl_status.pack(fill=tk.X, padx=8, pady=(2, 6))

    def setup_add(self):
        f = self.tab_add
        drop = tk.Label(f, text="⬇  拖拽 CAD 文件或文件夹到此处  ⬇\n支持 .dwg  .dxf  .dwt  .fas  .lsp  .pdf  等格式（自动识别改名/修改，只存增量）",
                        relief=tk.FLAT, bg=self.colors["primary_light"], fg=self.colors["primary_dark"],
                        font=("Microsoft YaHei", 13, "bold"), pady=18, cursor="hand2",
                        highlightthickness=2, highlightbackground=self.colors["primary"],
                        highlightcolor=self.colors["primary"])
        drop.pack(fill=tk.X, padx=8, pady=(6, 4))
        if HAS_DND:
            drop.drop_target_register(DND_FILES)
            drop.dnd_bind('<<Drop>>', self.on_drop)

        btns = ttk.Frame(f)
        btns.pack(fill=tk.X, padx=8, pady=2)
        ttk.Button(btns, text="➕ 添加文件", style="Primary.TButton", command=self.add_files).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="📁 添加文件夹", style="Primary.TButton", command=self.add_folder).pack(side=tk.LEFT, padx=2)
        ttk.Separator(btns, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)
        ttk.Button(btns, text="☑ 全选", command=lambda: self.set_all(True)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="☐ 全不选", command=lambda: self.set_all(False)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="🔄 反选", command=self.invert_selection).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="✕ 清空", command=self.clear_list).pack(side=tk.LEFT, padx=2)
        ttk.Separator(btns, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)
        ttk.Button(btns, text="🗑 入库（版本化）", style="Success.TButton", command=self.do_store).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="⚙ 清除后续默认", command=self._clear_merge_default).pack(side=tk.LEFT, padx=2)

        tree_frame = ttk.Frame(f)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.tree = ttk.Treeview(tree_frame, columns=("size", "type", "path"),
                                 show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="☑  文件/文件夹 (点击勾选)")
        self.tree.heading("size", text="大小")
        self.tree.heading("type", text="类型")
        self.tree.heading("path", text="路径")
        self.tree.column("#0", width=350)
        self.tree.column("size", width=80)
        self.tree.column("type", width=50)
        self.tree.column("path", width=250)
        sb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<Button-3>", self.on_tree_right_click)
        self.tree.tag_configure("evenrow", background=self.colors["alt_row"])
        self.tree.tag_configure("oddrow", background="white")

        opt_card = ttk.Frame(f, style="Card.TFrame")
        opt_card.pack(fill=tk.X, padx=8, pady=(2, 4))
        opt = ttk.Frame(opt_card, style="Card.TFrame")
        opt.pack(fill=tk.X, padx=6, pady=6)
        ttk.Label(opt, text="筛选:", style="Card.TLabel").pack(side=tk.LEFT)
        self.add_filter_exts = set()
        self._all_exts = set()
        self.add_filter_btn = ttk.Button(opt, text="全部", width=10, command=self.show_add_filter_popup)
        self.add_filter_btn.pack(side=tk.LEFT, padx=4)
        ttk.Label(opt, text="分类:", style="Card.TLabel").pack(side=tk.LEFT, padx=(12, 0))
        self.var_cat = tk.StringVar()
        ttk.Entry(opt, textvariable=self.var_cat, width=10).pack(side=tk.LEFT, padx=4)
        ttk.Label(opt, text="备注:", style="Card.TLabel").pack(side=tk.LEFT, padx=(12, 0))
        self.var_note = tk.StringVar()
        ttk.Entry(opt, textvariable=self.var_note, width=14).pack(side=tk.LEFT, padx=4)

        self.lbl_count = ttk.Label(f, text="📄 文件: 0  |  ☑ 选中: 0", style="Muted.TLabel")
        self.lbl_count.pack(padx=8, pady=(0, 4))

    # ---------------- 浏览管理页 ----------------
    def setup_manage(self):
        f = self.tab_manage
        sr = ttk.Frame(f)
        sr.pack(fill=tk.X, padx=8, pady=(6, 4))
        ttk.Label(sr, text="🔍 搜索:").pack(side=tk.LEFT)
        self.var_search = tk.StringVar()
        self.var_search.trace_add("write", lambda *a: self.schedule_search())
        ttk.Entry(sr, textvariable=self.var_search).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        ttk.Label(sr, text="类型:").pack(side=tk.LEFT, padx=(8, 0))
        self.var_type_filter = tk.StringVar(value="全部")
        type_cb = ttk.Combobox(sr, textvariable=self.var_type_filter, width=8, state="readonly")
        type_cb['values'] = ["全部", "*.dwg", "*.dxf", "*.dwt", "*.fas", "*.lsp", "*.vlx", "*.pdf",
                             "*.pc3", "*.ctb", "*.xls", "*.xlsx", "*.doc", "*.docx", "*.jpg", "*.png", "*.txt"]
        type_cb.pack(side=tk.LEFT, padx=4)
        type_cb.bind("<<ComboboxSelected>>", lambda e: self.schedule_refresh())
        ttk.Label(sr, text="项目:").pack(side=tk.LEFT, padx=(8, 0))
        self.var_proj_filter = tk.StringVar(value="全部")
        self.proj_btn = ttk.Button(sr, text="📂 全部", command=self.open_project_tree, width=18)
        self.proj_btn.pack(side=tk.LEFT, padx=4)
        ttk.Button(sr, text="⬆上级", command=self.go_parent_project, width=6).pack(side=tk.LEFT, padx=2)
        ttk.Button(sr, text="✕清空", command=self.clear_filters).pack(side=tk.LEFT, padx=4)

        btns2 = ttk.Frame(f)
        btns2.pack(fill=tk.X, padx=8, pady=2)
        ttk.Button(btns2, text="🔄 刷新", command=lambda: self.schedule_refresh()).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="💾 更新回库", command=self.update_back_to_db).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="⚙路径", command=self.show_sync_settings).pack(side=tk.LEFT, padx=2)
        ttk.Separator(btns2, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)
        ttk.Button(btns2, text="📤 导出选中", command=self.export_selected).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="📤 导出全部", command=self.export_all).pack(side=tk.LEFT, padx=2)
        ttk.Separator(btns2, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)
        ttk.Button(btns2, text="🔄 同步文件夹", style="Primary.TButton", command=self.show_sync_dialog).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="🔍 查重/合并", style="Primary.TButton", command=self.dedup_analysis).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="♻ 回收站", command=self.restore_deleted).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="🗑 删除选中", style="Danger.TButton", command=self.delete_selected).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns2, text="🧹 VACUUM", command=self.vacuum_db).pack(side=tk.LEFT, padx=2)

        tf = ttk.Frame(f)
        tf.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        cols = ("id", "filename", "size", "stored", "ratio", "kind", "ver", "type",
                "category", "project", "mtime", "time")
        self.tbl = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        titles = {"id": "ID", "filename": "文件名", "size": "大小", "stored": "存储后",
                  "ratio": "压缩率", "kind": "方式", "ver": "版本", "type": "类型",
                  "category": "分类", "project": "项目", "mtime": "本版时间", "time": "创建时间"}
        for c in cols:
            self.tbl.heading(c, text=titles[c])
        self.tbl.column("id", width=70, anchor=tk.CENTER)
        self.tbl.column("filename", width=220)
        self.tbl.column("size", width=75, anchor=tk.E)
        self.tbl.column("stored", width=75, anchor=tk.E)
        self.tbl.column("ratio", width=55, anchor=tk.CENTER)
        self.tbl.column("kind", width=50, anchor=tk.CENTER)
        self.tbl.column("ver", width=40, anchor=tk.CENTER)
        self.tbl.column("type", width=45, anchor=tk.CENTER)
        self.tbl.column("category", width=70)
        self.tbl.column("project", width=200)
        self.tbl.column("mtime", width=130)
        self.tbl.column("time", width=130)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tbl.yview)
        self.tbl.configure(yscrollcommand=sb.set)
        self.tbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tbl.bind("<Double-1>", self.on_double_click)
        self.tbl.bind("<Button-1>", self._on_tbl_click, add="+")
        self.tbl.bind("<Button-3>", self.on_right_click)
        self.tbl.bind("<<TreeviewSelect>>", self.on_select)

        self.tbl.tag_configure("evenrow", background=self.colors["alt_row"])
        self.tbl.tag_configure("folderrow", background="#DBEAFE", foreground="#1E40AF",
                               font=("Microsoft YaHei", 9, "bold"))
        self.tbl.tag_configure("deltarow", foreground="#059669")
        self.tbl.tag_configure("multiver", foreground="#D97706")
        self.tbl.tag_configure("subrow", foreground="#6B7280")
        self.tbl.tag_configure("subrow_delta", foreground="#059669")
        self.tbl.tag_configure("subrow_stale", foreground="#9CA3AF", font=("Microsoft YaHei", 9, "italic"))

        pg = ttk.Frame(f)
        pg.pack(fill=tk.X, padx=8, pady=(2, 6))
        ttk.Button(pg, text="◀ 上一页", command=self.prev_page).pack(side=tk.LEFT)
        self.lbl_page = ttk.Label(pg, text="1/1", font=("Microsoft YaHei", 9, "bold"))
        self.lbl_page.pack(side=tk.LEFT, padx=12)
        ttk.Button(pg, text="下一页 ▶", command=self.next_page).pack(side=tk.LEFT)
        self.lbl_db2 = ttk.Label(pg, text="", style="Muted.TLabel")
        self.lbl_db2.pack(side=tk.RIGHT, padx=8)

    def clear_filters(self):
        self.var_search.set("")
        self.var_type_filter.set("全部")
        self.proj_filter_path = ""
        self.proj_filter_prefix = False
        self.proj_filter_mode = "none"
        self.var_proj_filter.set("全部")
        self.proj_btn.config(text="📂 全部")
        self.page = 0
        self._refresh_table_async()
        self.lbl_status.config(text="已清空筛选条件")

    def schedule_search(self):
        if self.search_after_id:
            self.root.after_cancel(self.search_after_id)
        self.search_after_id = self.root.after(300, lambda: self.schedule_refresh())

    def schedule_refresh(self):
        if self.refresh_after_id:
            self.root.after_cancel(self.refresh_after_id)
        self.refresh_after_id = self.root.after(50, self._refresh_table_async)

    def _refresh_table_async(self):
        if not self.st:
            return
        kw = self.var_search.get().strip()
        type_filter = self.var_type_filter.get().strip()
        proj_path = self.proj_filter_path
        proj_prefix = self.proj_filter_prefix
        proj_mode = self.proj_filter_mode
        current_page = self.page
        self._refresh_id += 1
        req_id = self._refresh_id

        def worker():
            try:
                rows, total, total_pages, page = self.st.list_files(
                    kw=kw, ext=type_filter.lstrip('*').lower() if type_filter and type_filter != "全部" else '',
                    project=proj_path, project_prefix=proj_prefix, page=current_page + 1,
                    page_size=PAGE_SIZE)
                subdirs = None
                if proj_mode == "direct" and proj_path:
                    sub_prefix = proj_path + "\\"
                    sub_rows = self.st.conn.execute(
                        "SELECT DISTINCT project FROM files WHERE deleted=0 AND project>=? AND project<?",
                        (sub_prefix, sub_prefix + "\uffff")).fetchall()
                    child_paths = set()
                    for sr in sub_rows:
                        rest = sr[0][len(sub_prefix):]
                        first_sep = rest.find("\\")
                        if first_sep == -1:
                            child_paths.add(sr[0])
                        else:
                            child_paths.add(sub_prefix + rest[:first_sep])
                    subdirs = sorted(child_paths, key=lambda p: p.lower())
                stats = self.st.stats()
                proj_list = None
                if not self.all_projects:
                    proj_rows = self.st.conn.execute(
                        "SELECT DISTINCT project FROM files WHERE deleted=0 AND project IS NOT NULL AND project != '' ORDER BY project").fetchall()
                    proj_list = [r[0] for r in proj_rows]
                if req_id == self._refresh_id:
                    self.root.after(0, lambda: self._fill_table(rows, total, stats, proj_list,
                                                                total_pages, page, subdirs))
            except Exception as e:
                if req_id == self._refresh_id:
                    self.root.after(0, lambda: self.lbl_status.config(text=f"查询错误: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _fill_table(self, rows, total, stats, proj_list=None, total_pages=None, page=None, subdirs=None):
        self.tbl.delete(*self.tbl.get_children())
        self.mgr.clear_all()
        self._id_map = {}
        if subdirs:
            for sd in subdirs:
                dirname = os.path.basename(sd.rstrip("\\/"))
                self.tbl.insert("", tk.END, values=(
                    f"__DIR__{sd}", f"📁 {dirname}", "", "", "", "", "",
                    "<DIR>", "", sd, "", ""),
                    tags=("folderrow",))
        for i, r in enumerate(rows):
            # r: file_id, filename, project, ext, category, created, updated,
            #    version_no, md5, size, stored, kind, version_time, version_count
            fid, fn, proj, ext, cat, ctime, utime, vno, md5, size, stored, kind, vtime, vcount = r
            ratio = (1 - stored / size) * 100 if size and stored else 0
            tag = "evenrow" if i % 2 == 0 else ""
            if kind == 'delta':
                tag = (tag + " deltarow").strip()
            if vcount and vcount > 1:
                tag = (tag + " multiver").strip()
            ver_mark = f"{EXPAND_ARROW_COLLAPSED} {vcount}版" if vcount and vcount > 1 else ""
            short = fid[:8]
            self._id_map[short] = fid
            self.tbl.insert("", tk.END, values=(
                short, fn, fmt_size(size) if size else '', fmt_size(stored) if stored else '',
                f"{ratio:.0f}%", ('增量' if kind == 'delta' else ('全量' if kind == 'full' else '')),
                ver_mark, (ext or '').lstrip('.').upper(), cat or '', proj or '', vtime or '', ctime or ''),
                tags=(tag,) if tag else ())
        if total_pages is not None:
            self.total_pages = total_pages
        if page is not None:
            self.page = page
        self.lbl_page.config(text=f"{self.page+1}/{self.total_pages}")
        self.lbl_db2.config(
            text=f"共 {stats['files']} 个文件 | {stats['versions']} 个版本 | "
                 f"逻辑 {fmt_size(stats['logical_size'])} → 存储 {fmt_size(stats['stored_size'])} | "
                 f"去重省 {fmt_size(stats['dedup_saved'])} + 增量省 {fmt_size(stats['delta_saved'])}")
        if proj_list is not None:
            self.all_projects = proj_list

    def _show_project_tree_dialog(self, title, on_select):
        if not self.all_projects and self.st:
            proj_rows = self.st.conn.execute(
                "SELECT DISTINCT project FROM files WHERE deleted=0 AND project IS NOT NULL AND project != '' ORDER BY project").fetchall()
            self.all_projects = [r[0] for r in proj_rows]
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("520x620")
        win.transient(self.root)
        top = ttk.Frame(win)
        top.pack(fill=tk.X, padx=8, pady=(8, 4))
        ttk.Button(top, text="📋 全部/清空", style="Primary.TButton",
                   command=lambda: on_select("", False, win)).pack(side=tk.LEFT)
        ttk.Label(top, text="  双击节点选择 | 叶子=精确 目录=含子目录", style="Muted.TLabel").pack(side=tk.LEFT, padx=8)
        search_frame = ttk.Frame(win)
        search_frame.pack(fill=tk.X, padx=8, pady=2)
        ttk.Label(search_frame, text="🔍 过滤:").pack(side=tk.LEFT)
        sv = tk.StringVar()
        se = ttk.Entry(search_frame, textvariable=sv)
        se.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        tf = ttk.Frame(win)
        tf.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        tree = ttk.Treeview(tf, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        node_map = {}
        for proj in self.all_projects:
            parts = proj.split("\\")
            parent = ""
            cur_path = ""
            for i, part in enumerate(parts):
                cur_path = part if i == 0 else cur_path + "\\" + part
                if cur_path in node_map:
                    parent = node_map[cur_path]
                    continue
                short = part if len(part) <= 40 else part[:37] + "..."
                parent = tree.insert(parent, tk.END, text="📁 " + short, open=False, tags=(cur_path,))
                node_map[cur_path] = parent

        def do_filter(*a):
            kw = sv.get().strip().lower()
            for path, iid in node_map.items():
                if kw and kw not in path.lower():
                    tree.detach(iid)
                else:
                    p_iid = node_map.get("\\".join(path.split("\\")[:-1]), "")
                    tree.reattach(iid, p_iid, tk.END)
        sv.trace_add("write", do_filter)

        def on_dbl_click(event):
            iid = tree.focus()
            if not iid:
                return
            tags = tree.item(iid, "tags")
            if not tags:
                return
            path = tags[0]
            on_select(path, True, win)
        tree.bind("<Double-1>", on_dbl_click)

        def on_enter(event):
            iid = tree.focus()
            if iid:
                tags = tree.item(iid, "tags")
                if tags:
                    cnt = self.st.conn.execute(
                        "SELECT COUNT(*) FROM files WHERE deleted=0 AND (project=? OR project LIKE ?)",
                        (tags[0], tags[0] + "\\%")).fetchone()[0]
                    win.title(f"{title} - {tags[0]}: {cnt}个文件")
        tree.bind("<<TreeviewSelect>>", on_enter)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_y() + 50
        win.geometry(f"+{x}+{y}")
        win.grab_set()
        win.wait_window()

    def open_project_tree(self):
        self._show_project_tree_dialog("选择项目 (树形目录)", self._select_project_node)

    def _select_project_node(self, path, prefix, win):
        self.proj_filter_path = path
        self.proj_filter_prefix = prefix
        self.proj_filter_mode = "prefix" if prefix else ("exact" if path else "none")
        if not path:
            self.var_proj_filter.set("全部")
            self.proj_btn.config(text="📂 全部")
        else:
            short = path if len(path) <= 25 else "..." + path[-22:]
            label = f"📂 {short}{'\\*' if prefix else ''}"
            self.var_proj_filter.set(path)
            self.proj_btn.config(text=label)
        self.page = 0
        win.destroy()
        self._refresh_table_async()
        if path:
            self.lbl_status.config(text=f"已筛选: {path}{' (含子目录)' if prefix else ''}")
        else:
            self.lbl_status.config(text="已清除项目筛选")

    def go_parent_project(self):
        if not self.proj_filter_path:
            self.lbl_status.config(text="当前无项目筛选，无法向上")
            return
        was_direct = (self.proj_filter_mode == "direct")
        parent = os.path.dirname(self.proj_filter_path.rstrip("\\/"))
        if not parent or parent == self.proj_filter_path.rstrip("\\/"):
            self.proj_filter_path = ""
            self.proj_filter_prefix = False
            self.proj_filter_mode = "none"
            self.var_proj_filter.set("全部")
            self.proj_btn.config(text="📂 全部")
            self.page = 0
            self._refresh_table_async()
            self.lbl_status.config(text="已回到全部项目")
            return
        self.proj_filter_path = parent
        if was_direct:
            self.proj_filter_prefix = False
            self.proj_filter_mode = "direct"
        else:
            self.proj_filter_prefix = True
            self.proj_filter_mode = "prefix"
        short = parent if len(parent) <= 25 else "..." + parent[-22:]
        self.var_proj_filter.set(parent)
        self.proj_btn.config(text=f"📂 {short}{'\\*' if self.proj_filter_prefix else ''}")
        self.page = 0
        self._refresh_table_async()
        self.lbl_status.config(text=f"已向上筛选: {parent}")

    def on_select(self, event):
        items = self.tbl.selection()
        if not items:
            self.lbl_status.config(text="就绪")
            return
        if len(items) == 1:
            v = self.tbl.item(items[0], "values")
            self.lbl_status.config(
                text=f"选中: {v[0]}  {v[1]}  {v[2]}  方式:{v[5]}  版本:{v[6]}  分类:{v[8]}  项目:{v[9]}")
        else:
            self.lbl_status.config(text=f"已选中 {len(items)} 个文件")

    def prev_page(self):
        if self.page > 0:
            self.page -= 1
            self.lbl_page.config(text=f"{self.page+1}/{self.total_pages}")
            self.lbl_status.config(text=f"⏳ 加载第{self.page+1}页...")
            self._refresh_table_async()

    def next_page(self):
        if self.page < self.total_pages - 1:
            self.page += 1
            self.lbl_page.config(text=f"{self.page+1}/{self.total_pages}")
            self.lbl_status.config(text=f"⏳ 加载第{self.page+1}页...")
            self._refresh_table_async()

    def _fid_of(self, iid):
        """树行 → file_id（经 _id_map 反查完整 GUID）"""
        short = self.tbl.set(iid, "id")
        if not short or short.startswith("__DIR__"):
            return None
        return getattr(self, '_id_map', {}).get(short)

    def _on_tbl_click(self, event):
        iid = self.tbl.identify_row(event.y)
        if not iid:
            return
        col = self.tbl.identify_column(event.x)
        cols = self.tbl["columns"]
        try:
            ver_idx = cols.index("ver") + 1
        except ValueError:
            return
        if col != f"#{ver_idx}":
            return
        self.mgr.toggle(iid, "ver", event.x)

    def on_double_click(self, event):
        iid = self.tbl.focus()
        if not iid:
            return
        did = self.tbl.set(iid, "id")
        if did and did.startswith("__DIR__"):
            target = did[len("__DIR__"):]
            self.proj_filter_path = target
            self.proj_filter_prefix = False
            self.proj_filter_mode = "direct"
            self.var_proj_filter.set(target)
            short = target if len(target) <= 25 else "..." + target[-22:]
            self.proj_btn.config(text=f"📂 {short}")
            self.page = 0
            self._refresh_table_async()
            self.lbl_status.config(text=f"进入目录: {target}")
            return
        if did and did.startswith(_SUB_PREFIX):
            return
        ver_text = self.tbl.set(iid, "ver")
        vcount = 0
        try:
            if "版" in ver_text:
                vcount = int(ver_text.replace("版", "").strip(EXPAND_ARROW_COLLAPSED + EXPAND_ARROW_EXPANDED + " "))
        except Exception:
            vcount = 0
        if vcount > 1:
            fid = self._fid_of(iid)
            if not fid:
                return
            f = self.st.find_file(fid)
            if not f:
                return
            try:
                versions = self.st.file_versions(fid)
            except Exception:
                self.lbl_status.config(text="版本信息加载失败，无法选择版本")
                return
            cur_vno = 0
            try:
                cur_vno = self.st._latest_version(fid)[1]
            except Exception:
                pass
            picker_versions = [(v[1], v[2], v[8], v[6], v[1] == cur_vno) for v in versions]
            VersionPickerPopup(self.root, fid, f[1], picker_versions, on_action=self._on_picker_action)
            return
        self.run_file(iid)

    # ---------------- 拖拽/添加 ----------------
    def on_drop(self, event):
        paths = self.root.tk.splitlist(event.data)
        added_files = 0
        added_dirs = 0
        for p in paths:
            p = p.strip('{}')
            if os.path.isdir(p):
                self.add_folder_path(p)
                added_dirs += 1
            elif os.path.isfile(p):
                # 单文件拖入：直接版本化入库（自动识别 新文件/修改/改名）
                if os.path.splitext(p)[1].lower() in CAD_EXTS:
                    try:
                        r = self.st.add_file(p, category=self.var_cat.get().strip(),
                                             note=self.var_note.get().strip())
                        self._report_add_result(r, p)
                        added_files += 1
                    except Exception as e:
                        self.lbl_status.config(text=f"❌ 入库失败: {e}")
        self.update_count()
        if added_files:
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
        if added_files or added_dirs:
            self.lbl_status.config(
                text=f"✅ 直接入库 {added_files} 个文件, 添加 {added_dirs} 个文件夹到待入库列表")

    def _report_add_result(self, r, path):
        act = r.get('action', '')
        fn = os.path.basename(path)
        if act == 'new-file':
            self.lbl_status.config(
                text=f"🆕 新文件入库: {fn}  ({r.get('identified','')}, {fmt_size(r.get('size'))} → {fmt_size(r.get('stored'))})")
        elif act == 'new-version':
            kind = '增量' if r.get('kind') == 'delta' else '全量'
            self.lbl_status.config(
                text=f"📝 {fn} → v{r.get('version_no')} ({kind}, 存 {fmt_size(r.get('stored'))})  {r.get('identified','')}")
        elif act == 'rename':
            self.lbl_status.config(text=f"🔤 识别为改名: {r.get('old_name')} → {r.get('new_name')}（内容未变，零新增存储）")
        elif act == 'unchanged':
            self.lbl_status.config(text=f"⏭ 内容无变化: {fn}")
        elif act == 'ambiguous':
            self._ask_ambiguous(r, path)
        else:
            self.lbl_status.config(text=f"入库结果: {r}")

    def _ask_ambiguous(self, r, path, cat='', note=''):
        """相似文件确认弹窗。返回最终动作: new-version / new-file / skip / error"""
        cat = cat or self.var_cat.get().strip()
        note = note or self.var_note.get().strip()
        cands = r.get('candidates', [])
        fn = os.path.basename(path)

        default = load_default()
        if default and default.get('is_active'):
            action = default['action']
            try:
                if action == 'new-version':
                    fid = cands[0][0]
                    frow = self.st.find_file(fid)
                    with open(path, 'rb') as f:
                        raw = f.read()
                    r2 = self.st._new_version(fid, fn, frow[2], raw, md5_of(raw),
                                              note='后续默认自动合并', source_path=path)
                    self._report_add_result(r2, path)
                elif action == 'new-file':
                    r2 = self.st.add_file(path, force_new=True, category=cat, note=note)
                    self._report_add_result(r2, path)
                else:
                    r2 = {'action': 'skip'}
                increment_count()
                log_merge_decision('auto', action, fn)
                return r2.get('action', action)
            except Exception as e:
                self.lbl_status.config(text=f"❌ 自动处理失败: {e}")
                return 'error'
            finally:
                self.all_projects = []
                self.update_db_status()
                self._refresh_table_async()

        try:
            dlg = MergeConfirmDialog(self.root, fn, cands, multi=(len(cands) > 1))
            self.root.wait_window(dlg)
            action, set_as_default = dlg.result

            if set_as_default and action != 'skip':
                set_default(action)

            if action == 'skip':
                log_merge_decision('manual', 'skip', fn)
                return 'skip'
            if action == 'new-version':
                fid = cands[0][0]
                frow = self.st.find_file(fid)
                with open(path, 'rb') as f:
                    raw = f.read()
                r2 = self.st._new_version(fid, fn, frow[2], raw, md5_of(raw),
                                          note='用户指定合并', source_path=path)
                self._report_add_result(r2, path)
                log_merge_decision('manual', 'new-version', fn)
                return r2.get('action', 'new-version')
            r2 = self.st.add_file(path, force_new=True, category=cat, note=note)
            self._report_add_result(r2, path)
            log_merge_decision('manual', 'new-file', fn)
            return r2.get('action', 'new-file')
        except Exception as e:
            self.lbl_status.config(text=f"❌ 处理失败: {e}")
            return 'error'
        finally:
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()

    def add_files(self):
        files = filedialog.askopenfilenames(
            title="选择文件",
            filetypes=[("CAD文件", "*.dwg *.dxf *.dwt *.fas *.lsp *.pdf"), ("所有文件", "*.*")])
        for f in files:
            self.add_file_path(f)
        self.update_count()

    def add_folder(self):
        folder = filedialog.askdirectory(title="选择文件夹")
        if folder:
            self.add_folder_path(folder)
            self.update_count()

    def on_tree_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        text = self.tree.item(iid, "text")
        if text.startswith("☑") or text.startswith("☐"):
            self.toggle_check(iid)

    def on_tree_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        text = self.tree.item(iid, "text")
        sub = text[1:].strip() if (text.startswith("☑") or text.startswith("☐")) else text
        is_dir = sub.startswith("📁")
        name = sub[2:].strip() if (sub.startswith("📁") or sub.startswith("📄")) else sub
        label = "目录（含子内容）" if is_dir else "文件"
        if messagebox.askyesno("确认删除", f"确定从列表中删除{label}:\n{name}\n\n（仅从列表移除，不影响数据库和磁盘文件）"):
            try:
                self.tree.delete(iid)
                self.update_count()
                self.lbl_status.config(text=f"已删除: {name}")
            except Exception as e:
                self.lbl_status.config(text=f"删除失败: {e}")

    def toggle_check(self, iid):
        text = self.tree.item(iid, "text")
        if text.startswith("☑"):
            new = "☐" + text[1:]
            self.tree.item(iid, text=new)
            if text[1:].strip().startswith("📁"):
                for c in self.tree.get_children(iid):
                    self.set_check(c, False)
        elif text.startswith("☐"):
            new = "☑" + text[1:]
            self.tree.item(iid, text=new)
            if text[1:].strip().startswith("📁"):
                for c in self.tree.get_children(iid):
                    self.set_check(c, True)
        self.update_count()

    def set_check(self, iid, checked):
        text = self.tree.item(iid, "text")
        if not text:
            return
        mark = "☑" if checked else "☐"
        if text.startswith("☑") or text.startswith("☐"):
            self.tree.item(iid, text=mark + text[1:])
        else:
            self.tree.item(iid, text=mark + " " + text)
        sub = text[1:].strip() if (text.startswith("☑") or text.startswith("☐")) else text
        if sub.startswith("📁"):
            for c in self.tree.get_children(iid):
                self.set_check(c, checked)

    def _find_dir_node(self, full_path, parent=""):
        for c in self.tree.get_children(parent):
            tags = self.tree.item(c, "tags")
            if tags and tags[0] == full_path:
                return c
            r = self._find_dir_node(full_path, c)
            if r:
                return r
        return None

    def _file_exists_in_tree(self, fp):
        def search(parent):
            for c in self.tree.get_children(parent):
                if self.tree.set(c, "path") == fp:
                    return True
                if search(c):
                    return True
            return False
        return search("")

    def _reparent_descendants(self, parent_iid, parent_path):
        prefix = parent_path + os.sep
        to_move = []

        def collect(iid):
            for c in self.tree.get_children(iid):
                text = self.tree.item(c, "text")
                tags = self.tree.item(c, "tags")
                if tags and tags[0].startswith(prefix) and os.sep not in tags[0][len(prefix):]:
                    sub = text[1:].strip() if (text.startswith("☑") or text.startswith("☐")) else text
                    if sub.startswith("📁"):
                        to_move.append(c)
                collect(c)
        collect("")
        for c in to_move:
            self.tree.move(c, parent_iid, tk.END)

    def _find_or_create_dir_chain(self, dir_full_path):
        parts_path = os.path.splitdrive(dir_full_path)[1].lstrip(os.sep).lstrip("/").replace("/", os.sep)
        if not parts_path:
            return ""
        existing = self._find_dir_node(parts_path)
        if existing:
            return existing
        parts = parts_path.split(os.sep)
        parent = ""
        start_idx = 0
        cur_path = ""
        for i in range(len(parts) - 1, 0, -1):
            prefix = os.sep.join(parts[:i])
            found = self._find_dir_node(prefix)
            if found:
                parent = found
                start_idx = i
                cur_path = prefix
                break
        for i in range(start_idx, len(parts)):
            cur_path = parts[i] if i == 0 else cur_path + os.sep + parts[i]
            found = None
            for c in self.tree.get_children(parent):
                ct = self.tree.item(c, "text")
                if ct.endswith("📁 " + parts[i]):
                    found = c
                    break
            if not found:
                found = self.tree.insert(parent, tk.END, text="☑ 📁 " + parts[i],
                                         values=("", "文件夹", ""), open=True, tags=(cur_path,))
            parent = found
        return parent

    def add_file_path(self, fp, project=""):
        ext = os.path.splitext(fp)[1].lower()
        if ext not in CAD_EXTS:
            return
        if self._file_exists_in_tree(fp):
            return
        self._all_exts.add(ext)
        sz = os.path.getsize(fp)
        if not project:
            project = project_of(fp)
        parent = self._find_or_create_dir_chain(os.path.dirname(fp))
        iid = self.tree.insert(parent, tk.END, text="☑ 📄 " + os.path.basename(fp),
                               values=(fmt_size(sz), ext[1:].upper(), fp))
        self.tree.item(iid, tags=(project,))

    def add_folder_path(self, fp):
        full_path = os.path.splitdrive(fp)[1].lstrip(os.sep).lstrip("/").replace("/", os.sep)
        existing = self._find_dir_node(full_path)
        if existing:
            parent = existing
        else:
            parts = full_path.split(os.sep)
            ancestor_found = False
            for i in range(len(parts) - 1, 0, -1):
                if self._find_dir_node(os.sep.join(parts[:i])):
                    parent = self._find_or_create_dir_chain(fp)
                    ancestor_found = True
                    break
            if not ancestor_found:
                folder_name = os.path.basename(fp)
                parent = self.tree.insert("", tk.END, text="☑ 📁 " + folder_name,
                                          values=("", "文件夹", fp), open=True, tags=(full_path,))
                self._reparent_descendants(parent, full_path)
        total = 0
        cnt = 0
        for root, dirs, files in os.walk(fp):
            dirs.sort()
            files.sort()
            rel = os.path.relpath(root, fp)
            p = parent
            cur_full = os.path.splitdrive(root)[1].lstrip(os.sep).lstrip("/").replace("/", os.sep)
            if rel != ".":
                p = self._find_or_create_dir_chain(root)
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in CAD_EXTS:
                    continue
                fpath = os.path.join(root, fn)
                if self._file_exists_in_tree(fpath):
                    continue
                self._all_exts.add(ext)
                try:
                    fsz = os.path.getsize(fpath)
                except Exception:
                    fsz = 0
                total += fsz
                cnt += 1
                iid = self.tree.insert(p, tk.END, text="☑ 📄 " + fn,
                                       values=(fmt_size(fsz), ext[1:].upper(), fpath))
                self.tree.item(iid, tags=(cur_full,))
        if not existing:
            self.tree.item(parent, values=(f"{fmt_size(total)} ({cnt}个)", "文件夹", fp))

    def get_checked_files(self):
        result = []

        def collect(iid, parent_project):
            path = self.tree.set(iid, "path")
            text = self.tree.item(iid, "text")
            tags = self.tree.item(iid, "tags")
            item_project = tags[0] if tags and tags[0] else parent_project
            is_checked = text.startswith("☑")
            sub = text[1:].strip() if (text.startswith("☑") or text.startswith("☐")) else text
            if sub.startswith("📁"):
                for c in self.tree.get_children(iid):
                    collect(c, item_project)
            elif sub.startswith("📄") and is_checked and path and os.path.exists(path):
                result.append((path, item_project))
        for iid in self.tree.get_children():
            collect(iid, "")
        return result

    def set_all(self, checked):
        for iid in self.tree.get_children():
            self.set_check(iid, checked)
        self.update_count()

    def invert_selection(self):
        def invert(iid):
            text = self.tree.item(iid, "text")
            if text.startswith("☑"):
                self.tree.item(iid, text="☐" + text[1:])
            elif text.startswith("☐"):
                self.tree.item(iid, text="☑" + text[1:])
            for c in self.tree.get_children(iid):
                invert(c)
        for iid in self.tree.get_children():
            invert(iid)
        self.update_count()

    def show_add_filter_popup(self):
        if not self._all_exts:
            messagebox.showinfo("提示", "请先添加文件/文件夹，再筛选类型")
            return
        sorted_exts = sorted(self._all_exts)
        win = tk.Toplevel(self.root)
        win.title(f"筛选类型 (共{len(sorted_exts)}种)")
        win_h = min(120 + len(sorted_exts) * 24, 600)
        win.geometry(f"220x{win_h}")
        win.transient(self.root)
        win.resizable(False, False)
        f = ttk.Frame(win)
        f.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        top_btns = ttk.Frame(f)
        top_btns.pack(fill=tk.X, pady=(0, 6))
        vars_dict = {}
        ttk.Button(top_btns, text="全选", command=lambda: [v.set(True) for v in vars_dict.values()]).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_btns, text="全不选", command=lambda: [v.set(False) for v in vars_dict.values()]).pack(side=tk.LEFT, padx=2)
        ttk.Separator(f, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)
        if len(sorted_exts) > 20:
            cb_outer = ttk.Frame(f)
            cb_outer.pack(fill=tk.BOTH, expand=True)
            canvas = tk.Canvas(cb_outer, highlightthickness=0, width=200)
            sb = ttk.Scrollbar(cb_outer, orient=tk.VERTICAL, command=canvas.yview)
            cb_frame = ttk.Frame(canvas)
            cb_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.create_window((0, 0), window=cb_frame, anchor=tk.NW)
            canvas.configure(yscrollcommand=sb.set)
            canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
        else:
            cb_frame = ttk.Frame(f)
            cb_frame.pack(fill=tk.BOTH, expand=True)
        for ext in sorted_exts:
            var = tk.BooleanVar(value=ext in self.add_filter_exts if self.add_filter_exts else True)
            vars_dict[ext] = var
            ttk.Checkbutton(cb_frame, text=f"*{ext}", variable=var).pack(anchor=tk.W, padx=4, pady=1)
        ttk.Separator(f, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)
        bottom_btns = ttk.Frame(f)
        bottom_btns.pack(fill=tk.X, pady=(4, 0))

        def apply_filter():
            self.add_filter_exts = {ext for ext, var in vars_dict.items() if var.get()}
            if self.add_filter_exts and len(self.add_filter_exts) < len(sorted_exts):
                label = ",".join(sorted(e.lstrip('.') for e in self.add_filter_exts))
                if len(label) > 12:
                    label = label[:10] + ".."
                self.add_filter_btn.config(text=label)
            else:
                self.add_filter_exts = set()
                self.add_filter_btn.config(text="全部")
            self.filter_tree()
            win.destroy()
        ttk.Button(bottom_btns, text="✅应用", style="Primary.TButton", command=apply_filter).pack(side=tk.LEFT)
        ttk.Button(bottom_btns, text="取消", command=win.destroy).pack(side=tk.LEFT, padx=8)

    def filter_tree(self):
        target_exts = self.add_filter_exts if self.add_filter_exts else None

        def apply(iid):
            text = self.tree.item(iid, "text")
            sub = text[1:].strip() if (text.startswith("☑") or text.startswith("☐")) else text
            if sub.startswith("📄"):
                ext = os.path.splitext(sub[2:].strip())[1].lower()
                if target_exts and ext not in target_exts:
                    self.tree.detach(iid)
                else:
                    self.tree.reattach(iid, self.tree.parent(iid), tk.END)
            elif sub.startswith("📁"):
                for c in list(self.tree.get_children(iid)):
                    apply(c)
        for iid in self.tree.get_children():
            apply(iid)

    def clear_list(self):
        self.tree.delete(*self.tree.get_children())
        self._all_exts = set()
        self.add_filter_exts = set()
        self.add_filter_btn.config(text="全部")
        self.update_count()

    def update_count(self):
        files = self.get_checked_files()
        total = 0

        def count_all(iid):
            nonlocal total
            for c in self.tree.get_children(iid):
                text = self.tree.item(c, "text")
                if text.startswith("☑") or text.startswith("☐"):
                    sub = text[1:].strip()
                    if sub.startswith("📄"):
                        total += 1
                count_all(c)
        count_all("")
        self.lbl_count.config(text=f"📄 文件: {total}  |  ☑ 选中: {len(files)}")

    def do_store(self):
        files = self.get_checked_files()
        if not files:
            messagebox.showwarning("提示", "没有选中任何文件!")
            return
        cat = self.var_cat.get().strip()
        note = self.var_note.get().strip()
        self.lbl_status.config(text=f"正在版本化入库 {len(files)} 个文件...")
        self.root.update()

        def worker():
            added = 0
            versions = 0
            renames = 0
            errors = 0
            pending = []  # 相似文件待人工确认 [(path, result)]
            t0 = time.time()
            for i, (fpath, fproj) in enumerate(files):
                try:
                    r = self.st.add_file(fpath, category=cat, note=note)
                    a = r.get('action', '')
                    if a in ('new-file',):
                        added += 1
                    elif a == 'new-version':
                        versions += 1
                    elif a == 'rename':
                        renames += 1
                    elif a == 'ambiguous':
                        # 后台不能弹窗：先收集，主循环结束后逐个人工确认
                        pending.append((fpath, r))
                    elif a == 'error':
                        errors += 1
                except Exception:
                    errors += 1
                if i % 10 == 0 or i == len(files) - 1:
                    self.root.after(0, lambda i=i: self.lbl_status.config(
                        text=f"[{i+1}/{len(files)}] 入库中..."))
            elapsed = time.time() - t0
            counts = (added, versions, renames, errors, len(files), elapsed)
            self.root.after(0, lambda: self._resolve_pending(pending, cat, note, counts))
        threading.Thread(target=worker, daemon=True).start()

    def _resolve_pending(self, pending, cat, note, counts):
        """批量入库结束后，在主线程逐个人工确认相似文件，然后汇报结果"""
        added, versions, renames, errors, total, elapsed = counts
        auto_count = 0
        for fpath, r in pending:
            default_active = bool(load_default())
            act = self._ask_ambiguous(r, fpath, cat, note)
            if default_active:
                auto_count += 1
            if act == 'new-version':
                versions += 1
            elif act == 'new-file':
                added += 1
            elif act != 'skip':
                errors += 1
        self._store_done(added, versions, renames, errors, total, elapsed, auto_count)

    def _store_done(self, added, versions, renames, errors, total, elapsed, auto_count=0):
        auto_tag = f" 自动处理{auto_count}" if auto_count else ""
        self.lbl_status.config(
            text=f"✅ 完成! 新文件{added} 新版本{versions} 改名{renames} 失败{errors} 共{total} 耗时{elapsed:.1f}s{auto_tag}")
        self.all_projects = []
        self.update_db_status()
        self._refresh_table_async()
        messagebox.showinfo("完成",
                            f"新文件: {added}\n新版本(增量): {versions}\n改名识别: {renames}\n失败: {errors}\n"
                            f"自动处理: {auto_count}\n总计: {total}\n耗时: {elapsed:.1f}s")

    def update_db_status(self):
        if not self.st:
            return
        try:
            s = self.st.stats()
            self.lbl_db.config(
                text=f"📊 文件: {s['files']}  |  版本: {s['versions']} ({s['kind_counts']})  |  "
                     f"逻辑 {fmt_size(s['logical_size'])} → 存储 {fmt_size(s['stored_size'])}  |  "
                     f"去重省 {fmt_size(s['dedup_saved'])} 增量省 {fmt_size(s['delta_saved'])}")
        except Exception:
            self.lbl_db.config(text="📊 无法读取数据库")
        self._update_default_status()

    def _update_default_status(self):
        try:
            d = load_default()
            if d and d.get('is_active'):
                act_map = {'new-version': '合并', 'new-file': '新文件', 'skip': '跳过'}
                act_label = act_map.get(d['action'], d['action'])
                prefix = f"⚙ 默认:{act_label} | 计数:{d.get('auto_count', 0)} | "
                cur = self.lbl_status.cget("text") or ""
                if not cur.startswith("⚙"):
                    self.lbl_status.config(text=prefix + cur)
            else:
                cur = self.lbl_status.cget("text") or ""
                if cur.startswith("⚙"):
                    parts = cur.split(" | ", 2)
                    if len(parts) >= 3:
                        self.lbl_status.config(text=parts[2])
        except Exception:
            pass

    def _clear_merge_default(self):
        ok, archived = clear_default()
        if archived is not None:
            messagebox.showinfo("清除后续默认", "已清除后续默认行为。")
        elif ok:
            messagebox.showinfo("清除后续默认", "当前无后续默认行为。")
        else:
            messagebox.showwarning("清除后续默认",
                                   "已清除（本次会话生效），持久化清除失败，重启后可能仍生效。")
        self._update_default_status()
        log_merge_decision('manual', 'skip', '<reset>')

    # ---------------- 打开 / 监视 / 回库 ----------------
    def run_file(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        f = self.st.find_file(fid)
        if not f:
            return
        fname = f[1]
        try:
            data = self.st.export(fid)
        except Exception as e:
            messagebox.showerror("打开失败", f"无法还原文件内容:\n{e}")
            return
        db_md5 = md5_of(data)
        proj = f[2] or ''
        from_disk = False
        use_path = None
        match = self._smart_match_path(proj, fname, db_md5)
        if match.status != MatchStatus.NO_MATCH and match.disk_path:
            disk_path = match.disk_path
            if match.status == MatchStatus.SMART_MATCHED:
                if messagebox.askyesno("自动匹配路径", f"已搜索到:\n{match.drive}\n\n是否使用并保存?"):
                    cfg = self._load_sync_config()
                    cfg["root_dir"] = match.drive
                    self._save_sync_config(cfg)
                    self._invalidate_cache()
            if os.path.exists(disk_path):
                try:
                    with open(disk_path, 'rb') as df:
                        disk_data = df.read()
                    if hashlib.md5(disk_data).hexdigest() == db_md5:
                        use_path = disk_path
                        from_disk = True
                    else:
                        choice = messagebox.askyesnocancel(
                            "磁盘文件已修改",
                            f"磁盘文件与数据库版本不一致:\n{disk_path}\n\n"
                            f"是 = 用数据库版本覆盖磁盘文件\n否 = 打开磁盘上的当前版本\n取消 = 不打开")
                        if choice is None:
                            return
                        if choice:
                            with open(disk_path, 'wb') as f2:
                                f2.write(data)
                        use_path = disk_path
                        from_disk = True
                except Exception:
                    pass
        if not use_path:
            tmpdir = os.path.join(os.environ.get("TEMP", "."), "CAD存储器V2_运行")
            os.makedirs(tmpdir, exist_ok=True)
            use_path = os.path.join(tmpdir, fname)
            with open(use_path, 'wb') as f2:
                f2.write(data)
        mtime = os.path.getmtime(use_path)
        self.opened_files[use_path] = (fid, mtime, fname, from_disk)
        self._modified_notified = False
        try:
            os.startfile(use_path)
            if from_disk:
                loc = "磁盘" if match.status == MatchStatus.CONFIGURED_VALID else f"磁盘-自动匹配 {match.drive}"
            else:
                loc = "临时"
            self.lbl_status.config(text=f"已打开({loc}): {fname}  (修改后点「💾更新回库」自动存为增量新版本)")
            self.start_watching()
        except Exception as e:
            self.lbl_status.config(text=f"打开失败: {e}")

    def start_watching(self):
        if self.watch_after_id:
            return
        self.watch_after_id = self.root.after(2000, self._watch_tick)

    def _watch_tick(self):
        modified = []
        for tmppath, (fid, old_mtime, fname, from_disk) in list(self.opened_files.items()):
            if not os.path.exists(tmppath):
                continue
            try:
                cur_mtime = os.path.getmtime(tmppath)
            except Exception:
                continue
            if cur_mtime > old_mtime:
                modified.append((tmppath, fid, fname, cur_mtime, from_disk))
        if modified:
            names = ", ".join(m[2] for m in modified)
            self.lbl_status.config(text=f"📝 检测到修改: {names}  (点「💾更新回库」保存为增量新版本)")
            if HAS_TRAY and self.tray_icon and not self.root.state() == 'normal' and not self._modified_notified:
                self.tray_icon.notify(f"检测到修改: {names}", "CAD图纸存储器 V2")
                self._modified_notified = True
        self.watch_after_id = self.root.after(2000, self._watch_tick)

    def update_back_to_db(self):
        if not self.opened_files:
            messagebox.showinfo("提示", "没有已打开的文件。请先双击打开文件。")
            return
        modified = []
        for tmppath, (fid, old_mtime, fname, from_disk) in list(self.opened_files.items()):
            if not os.path.exists(tmppath):
                continue
            try:
                cur_mtime = os.path.getmtime(tmppath)
            except Exception:
                continue
            if cur_mtime > old_mtime:
                modified.append((tmppath, fid, fname, cur_mtime, from_disk))
        if not modified:
            messagebox.showinfo("提示", "没有检测到修改的文件。")
            return
        names = "\n".join(f"  • {m[2]}" for m in modified)
        if not messagebox.askyesno("确认更新", f"以下文件已修改，是否作为新版本存回数据库?\n{names}\n\n(旧版本保留，可随时回滚)"):
            return
        cfg = self._load_sync_config()
        root_dir = cfg.get("root_dir", "").rstrip("\\/")
        sync_dir = cfg.get("sync_dir", "").rstrip("\\/")
        results = []
        disk_synced = 0
        disk_fail = 0
        for tmppath, fid, fname, cur_mtime, from_disk in modified:
            try:
                proj = self.st.current_project(fid)
                r = self.st.add_file(tmppath, note='编辑回库', project=proj)
                results.append((fname, r))
                proj = self.st.current_project(fid)
                if not from_disk and root_dir and proj:
                    disk_path = self._resolve_disk_path(root_dir, proj, fname)
                    try:
                        os.makedirs(os.path.dirname(disk_path), exist_ok=True)
                        with open(disk_path, 'wb') as df:
                            df.write(self.st.export(fid))
                        disk_synced += 1
                    except Exception:
                        disk_fail += 1
                if sync_dir and proj:
                    sp = self._resolve_disk_path(sync_dir, proj, fname)
                    try:
                        os.makedirs(os.path.dirname(sp), exist_ok=True)
                        if not os.path.exists(sp) or hashlib.md5(open(sp, 'rb').read()).hexdigest() != self.st.file_disk_md5(fid):
                            with open(sp, 'wb') as df:
                                df.write(self.st.export(fid))
                    except Exception:
                        pass
            except Exception as e:
                results.append((fname, {'action': 'error', 'msg': str(e)}))
            self.opened_files[tmppath] = (fid, cur_mtime, fname, from_disk)
        parts = []
        n_ver = sum(1 for _, r in results if r.get('action') == 'new-version')
        n_new = sum(1 for _, r in results if r.get('action') == 'new-file')
        n_unch = sum(1 for _, r in results if r.get('action') == 'unchanged')
        if n_ver:
            parts.append(f"新版本{n_ver}")
        if n_new:
            parts.append(f"新文件{n_new}")
        if n_unch:
            parts.append(f"无变化{n_unch}")
        msg = "✅ 已处理: " + (" | ".join(parts) if parts else "无")
        if disk_synced:
            msg += f" | 同步磁盘{disk_synced}"
        if disk_fail:
            msg += f" | 磁盘失败{disk_fail}"
        self.lbl_status.config(text=msg)
        self._modified_notified = False
        self.all_projects = []
        self.update_db_status()
        self._refresh_table_async()

    # ---------------- 右键菜单 ----------------
    def on_right_click(self, event):
        iid = self.tbl.identify_row(event.y)
        if not iid:
            return
        self.tbl.selection_set(iid)
        self.tbl.focus(iid)
        if self._popup_win and self._popup_win.winfo_exists():
            self._popup_win.destroy()
        win = tk.Toplevel()
        win.title("操作菜单")
        win.resizable(False, False)
        self._popup_win = win

        def do_action(cmd):
            win.destroy()
            self._popup_win = None
            try:
                cmd()
            except Exception as e:
                self.lbl_status.config(text=f"操作失败: {e}")
        did_val = self.tbl.set(iid, "id")
        is_dir = bool(did_val and did_val.startswith("__DIR__"))
        is_sub = bool(did_val and did_val.startswith(_SUB_PREFIX))
        if is_sub:
            actions = [
                ("▶ 打开此版本", lambda: self.mgr.act_on_subrow(iid, ACTION_OPEN)),
                ("📤 导出此版本", lambda: self.mgr.act_on_subrow(iid, ACTION_EXPORT)),
                ("⏪ 回滚到此版本", lambda: self.mgr.act_on_subrow(iid, ACTION_ROLLBACK)),
            ]
        elif is_dir:
            target = did_val[len("__DIR__"):]
            actions = [
                ("📂 进入此目录", lambda: self._enter_dir(target)),
                ("📁 打开磁盘文件夹", lambda: self._open_disk_folder_by_path(target)),
                ("📥 从磁盘同步此目录", lambda: self.sync_dir_from_disk(None, proj_override=target)),
                ("📤 同步此目录到磁盘", lambda: self.sync_dir_to_disk(None, proj_override=target)),
                ("🗑 删除此目录", lambda: self.delete_project_dir(None, proj_override=target)),
            ]
        else:
            actions = [
                ("▶ 运行/打开", lambda: self.run_file(iid)),
                ("📜 版本历史/回滚", lambda: self.show_version_history(iid)),
                ("💾 更新回数据库", self.update_back_to_db),
                ("📤 导出此文件", lambda: self.export_one(iid)),
                ("📥 另存为新文件", lambda: self.save_as_to_db(iid)),
                ("📂 显示同目录下文件", lambda: self.show_same_project_files(iid)),
                ("📁 打开磁盘文件夹", lambda: self._open_disk_folder_by_iid(iid)),
                ("📥 从磁盘同步此目录", lambda: self.sync_dir_from_disk(iid)),
                ("📤 同步此目录到磁盘", lambda: self.sync_dir_to_disk(iid)),
                ("✏ 编辑/重命名", self.edit_selected),
                ("🗑 删除选中", self.delete_selected),
                ("🗑 删除此目录(项目)", lambda: self.delete_project_dir(iid)),
            ]
        for label, cmd in actions:
            ttk.Button(win, text=label, command=lambda c=cmd: do_action(c)).pack(fill=tk.X, padx=6, pady=2)
        ttk.Button(win, text="✕ 关闭", command=lambda: [win.destroy(), setattr(self, '_popup_win', None)]).pack(fill=tk.X, padx=6, pady=2)
        win.update_idletasks()
        x = min(event.x_root, win.winfo_screenwidth() - win.winfo_width() - 10)
        y = min(event.y_root, win.winfo_screenheight() - win.winfo_height() - 10)
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")

        def close_popup(e):
            if self._popup_win and self._popup_win.winfo_exists():
                self._popup_win.destroy()
                self._popup_win = None
        self._popup_bind_id = self.root.bind("<Button-1>", close_popup, add="+")
        win.protocol("WM_DELETE_WINDOW", lambda: [win.destroy(), setattr(self, '_popup_win', None)])
        win.bind("<Destroy>", lambda e: self.root.unbind("<Button-1>", self._popup_bind_id) if hasattr(self, '_popup_bind_id') else None)

    def _enter_dir(self, target):
        self.proj_filter_path = target
        self.proj_filter_prefix = False
        self.proj_filter_mode = "direct"
        self.var_proj_filter.set(target)
        short = target if len(target) <= 25 else "..." + target[-22:]
        self.proj_btn.config(text=f"📂 {short}")
        self.page = 0
        self._refresh_table_async()
        self.lbl_status.config(text=f"进入目录: {target}")

    def show_same_project_files(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        proj = self.st.current_project(fid)
        if not proj:
            messagebox.showinfo("提示", "该文件没有项目信息。")
            return
        self.proj_filter_path = proj
        self.proj_filter_prefix = False
        self.proj_filter_mode = "direct"
        self.var_proj_filter.set(proj)
        short = proj if len(proj) <= 25 else "..." + proj[-22:]
        self.proj_btn.config(text=f"📂 {short}")
        self.page = 0
        self._refresh_table_async()
        self.lbl_status.config(text=f"已筛选目录: {proj} (仅直接文件+子目录)")

    # ---------------- 版本操作三方法（供历史窗口/子行/选择面板复用） ----------------
    def _open_version(self, fid, vno, fname, source, on_done=None):
        try:
            raw = self.st.export(fid, vno)
        except Exception as e:
            messagebox.showerror("无法还原该版本内容", str(e))
            if on_done:
                on_done(False)
            return
        tmpdir = os.path.join(os.environ.get("TEMP", "."), "CAD存储器V2_运行")
        os.makedirs(tmpdir, exist_ok=True)
        p = os.path.join(tmpdir, f"v{vno}_" + fname)
        with open(p, 'wb') as fp:
            fp.write(raw)
        try:
            os.startfile(p)
            self.lbl_status.config(text=f"[{source}] 已打开 v{vno}: {fname}")
            if on_done:
                on_done(True)
        except Exception as e:
            messagebox.showerror("打开失败", str(e))
            if on_done:
                on_done(False)

    def _export_version(self, fid, vno, fname, source, on_done=None):
        path = filedialog.asksaveasfilename(title="导出版本", initialfile=fname)
        if not path:
            return
        try:
            self.st.export(fid, vno, path)
            self.lbl_status.config(text=f"[{source}] 已导出 v{vno} → {path}")
            if on_done:
                on_done(True)
        except Exception as e:
            messagebox.showerror("导出失败", str(e))
            if on_done:
                on_done(False)

    def _rollback_version(self, fid, vno, fname, source, on_done=None):
        if not messagebox.askyesno("回滚确认",
                                   f"将把 v{vno} 的内容生成为最新版本？\n(历史版本全部保留，可随时再回滚)"):
            return
        try:
            r = self.st.rollback(fid, vno)
            self.lbl_status.config(text=f"✅ [{source}] 已回滚到 v{vno} 内容（生成为 v{r['version_no']}）")
            self.update_db_status()
            self._refresh_table_async()
            if on_done:
                on_done(True)
        except ValueError:
            messagebox.showerror("该版本已不存在", "可能已被彻底删除")
            if on_done:
                on_done(False)
        except Exception as e:
            messagebox.showerror("回滚失败", str(e))
            if on_done:
                on_done(False)

    def _on_picker_action(self, action, vno):
        iid = self.tbl.focus()
        fid = self._fid_of(iid) if iid else None
        if not fid:
            messagebox.showerror("文件已不存在", "该文件可能已被删除")
            return
        f = self.st.find_file(fid)
        if not f:
            messagebox.showerror("文件已不存在", "该文件可能已被删除")
            return
        fname = f[1]
        if action == ACTION_OPEN:
            self._open_version(fid, vno, fname, source=SOURCE_PICKER)
        elif action == ACTION_EXPORT:
            self._export_version(fid, vno, fname, source=SOURCE_PICKER)
        elif action == ACTION_ROLLBACK:
            self._rollback_version(fid, vno, fname, source=SOURCE_PICKER)

    # ---------------- 版本历史 ----------------
    def show_version_history(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        f = self.st.find_file(fid)
        if not f:
            return
        versions = self.st.file_versions(fid)
        win = tk.Toplevel(self.root)
        win.title(f"📜 版本历史 - {f[1]}")
        win.geometry("860x520")
        win.transient(self.root)
        top = ttk.Frame(win)
        top.pack(fill=tk.X, padx=10, pady=(10, 4))
        ttk.Label(top, text=f"{f[1]}", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(top, text=f"    项目: {f[2] or '-'}  |  {len(versions)} 个版本  |  绿色=增量存储",
                  style="Muted.TLabel").pack(side=tk.LEFT)
        tf = ttk.Frame(win)
        tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        cols = ("no", "name", "size", "stored", "kind", "time", "note")
        tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for c, t in zip(cols, ["版本", "当时名称", "原大小", "存储", "方式", "时间", "备注"]):
            tree.heading(c, text=t)
        tree.column("no", width=55, anchor=tk.CENTER)
        tree.column("name", width=220)
        tree.column("size", width=80, anchor=tk.E)
        tree.column("stored", width=80, anchor=tk.E)
        tree.column("kind", width=55, anchor=tk.CENTER)
        tree.column("time", width=140)
        tree.column("note", width=160)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tree.tag_configure("delta", foreground="#059669")
        for v in versions:
            tree.insert("", tk.END, values=(
                f"v{v[1]}", v[2], fmt_size(v[4]), fmt_size(v[5]),
                '增量' if v[6] == 'delta' else '全量', v[8], v[7] or ''),
                tags=("delta",) if v[6] == 'delta' else ())
        if versions:
            tree.selection_set(tree.get_children()[-1])

        def cur_vno():
            sel = tree.selection()
            if not sel:
                return None
            return int(str(tree.item(sel[0], "values")[0])[1:])

        def _do_open():
            vno = cur_vno()
            if vno is not None:
                self._open_version(fid, vno, f[1], source=SOURCE_HISTORY)

        def _do_export():
            vno = cur_vno()
            if vno is not None:
                self._export_version(fid, vno, f[1], source=SOURCE_HISTORY)

        def _do_rollback():
            vno = cur_vno()
            if vno is not None:
                self._rollback_version(fid, vno, f[1], source=SOURCE_HISTORY,
                                       on_done=lambda ok: win.destroy() if ok else None)

        btns = ttk.Frame(win)
        btns.pack(fill=tk.X, padx=10, pady=(4, 10))
        ttk.Button(btns, text="▶ 打开此版本", command=_do_open).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="📤 导出此版本", command=_do_export).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="⏪ 回滚到此版本", style="Warning.TButton", command=_do_rollback).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="✕ 关闭", command=win.destroy).pack(side=tk.LEFT, padx=8)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_y() + 50
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    # ---------------- 编辑 / 另存 / 导出 ----------------
    def edit_selected(self):
        iid = self.tbl.focus()
        if not iid:
            return
        fid = self._fid_of(iid)
        if not fid:
            return
        f = self.st.find_file(fid)
        if not f:
            return
        win = tk.Toplevel(self.root)
        win.title("✏ 编辑文件信息")
        win.geometry("480x300")
        win.transient(self.root)
        frm = ttk.Frame(win)
        frm.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)
        ttk.Label(frm, text="文件名:").pack(anchor=tk.W)
        var_name = tk.StringVar(value=f[1])
        ttk.Entry(frm, textvariable=var_name).pack(fill=tk.X, pady=(0, 8))
        ttk.Label(frm, text="分类:").pack(anchor=tk.W)
        var_cat = tk.StringVar(value=f[4] or '')
        ttk.Entry(frm, textvariable=var_cat).pack(fill=tk.X, pady=(0, 8))
        ttk.Label(frm, text="项目(目录):").pack(anchor=tk.W)
        var_proj = tk.StringVar(value=f[2] or '')
        ttk.Entry(frm, textvariable=var_proj).pack(fill=tk.X, pady=(0, 8))
        ttk.Label(frm, text="备注:").pack(anchor=tk.W)
        var_note = tk.StringVar(value=f[5] or '')
        ttk.Entry(frm, textvariable=var_note).pack(fill=tk.X, pady=(0, 12))
        ttk.Label(frm, text="提示：改名只改当前名称，历史版本保留当时的名称；内容不变。",
                  style="Muted.TLabel", wraplength=440).pack(anchor=tk.W)

        def save():
            new_name = var_name.get().strip()
            if new_name and new_name != f[1]:
                self.st.rename_file(fid, new_name)
            self.st.set_meta(fid, category=var_cat.get().strip(),
                             project=var_proj.get().strip(), note=var_note.get().strip())
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
            self.lbl_status.config(text=f"✅ 已更新: {new_name or f[1]}")
            win.destroy()
        ttk.Button(frm, text="💾 保存", style="Primary.TButton", command=save).pack(side=tk.LEFT)
        ttk.Button(frm, text="取消", command=win.destroy).pack(side=tk.LEFT, padx=8)

    def save_as_to_db(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        f = self.st.find_file(fid)
        if not f:
            return
        new_name = simpledialog.askstring("另存为新文件", "新文件名:", initialvalue=f[1])
        if not new_name:
            return
        try:
            raw = self.st.export(fid)
            # 写到临时文件再按新名字入库（force_new 保证独立文件）
            tmpdir = os.path.join(os.environ.get("TEMP", "."), "CAD存储器V2_运行")
            os.makedirs(tmpdir, exist_ok=True)
            tmp = os.path.join(tmpdir, new_name)
            with open(tmp, 'wb') as fp:
                fp.write(raw)
            r = self.st.add_file(tmp, category=f[4] or '', note=f"另存自 {f[1]}",
                                 force_new=True, project=f[2])
            try:
                os.remove(tmp)
            except Exception:
                pass
            self.lbl_status.config(text=f"已另存为新文件: {new_name} ({r.get('identified','')})")
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
        except Exception as e:
            messagebox.showerror("失败", str(e))

    def export_one(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        f = self.st.find_file(fid)
        path = filedialog.asksaveasfilename(title="导出文件", initialfile=f[1] if f else None)
        if path:
            self.st.export(fid, None, path)
            self.lbl_status.config(text=f"已导出: {path}")

    def export_selected(self):
        items = self.tbl.selection()
        if not items:
            messagebox.showwarning("提示", "请先选择行!")
            return
        folder = filedialog.askdirectory(title="选择导出目录")
        if not folder:
            return
        cnt = 0
        for iid in items:
            fid = self._fid_of(iid)
            if not fid:
                continue
            f = self.st.find_file(fid)
            if f:
                self.st.export(fid, None, os.path.join(folder, f[1]))
                cnt += 1
        self.lbl_status.config(text=f"已导出 {cnt} 个到 {folder}")

    def export_all(self):
        folder = filedialog.askdirectory(title="选择导出目录")
        if not folder:
            return

        def worker():
            cnt = 0
            for (fid,) in self.st.conn.execute("SELECT file_id FROM files WHERE deleted=0").fetchall():
                f = self.st.find_file(fid)
                if f:
                    self.st.export(fid, None, os.path.join(folder, f[1]))
                    cnt += 1
                    if cnt % 20 == 0:
                        self.root.after(0, lambda c=cnt: self.lbl_status.config(text=f"导出中... {c}"))
            self.root.after(0, lambda: self.lbl_status.config(text=f"已导出全部 {cnt} 个到 {folder}"))
        threading.Thread(target=worker, daemon=True).start()

    # ---------------- 查重 / 合并 ----------------
    def dedup_analysis(self):
        if not self.st:
            return
        self.lbl_status.config(text="🔍 正在分析重复/相似文件...")

        def worker():
            try:
                dups = self.st.duplicate_contents()
                groups = self.st.similar_name_groups()
                self.root.after(0, lambda: self._show_dedup_window(dups, groups))
            except Exception as e:
                self.root.after(0, lambda: self.lbl_status.config(text=f"分析失败: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _show_dedup_window(self, dups, groups):
        win = tk.Toplevel(self.root)
        win.title("🔍 查重 / 合并")
        win.geometry("960x640")
        win.transient(self.root)
        nb = ttk.Notebook(win)
        nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # --- Tab1: 重复内容（同一份内容被多个文件引用）---
        t1 = ttk.Frame(nb)
        nb.add(t1, text=f"  重复内容 ({len(dups)}组)  ")
        if not dups:
            ttk.Label(t1, text="✅ 没有跨文件重复的内容", style="Title.TLabel").pack(pady=40)
        else:
            ttk.Label(t1, text="以下内容在多个文件中重复存储。合并后只保留一份物理内容。",
                      style="Muted.TLabel").pack(anchor=tk.W, padx=8, pady=(8, 2))
            tf = ttk.Frame(t1)
            tf.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
            cols = ("name", "project", "size", "fid")
            tree = ttk.Treeview(tf, columns=cols, show="tree headings", selectmode="none")
            tree.heading("#0", text="选择")
            tree.column("#0", width=220)
            for c, t in zip(cols, ["文件名", "项目", "大小", "file_id"]):
                tree.heading(c, text=t)
            tree.column("name", width=220)
            tree.column("project", width=240)
            tree.column("size", width=80, anchor=tk.E)
            tree.column("fid", width=180)
            sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tree.yview)
            tree.configure(yscrollcommand=sb.set)
            tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            tree.tag_configure("grp", background="#DBEAFE")
            checked = set()
            for md5, size, n in dups:
                rows = self.st.conn.execute(
                    """SELECT DISTINCT v.file_id, f.filename, f.project FROM versions v
                       JOIN files f ON f.file_id=v.file_id
                       WHERE v.md5_hash=? AND f.deleted=0 ORDER BY f.created_time""", (md5,)).fetchall()
                pnode = tree.insert("", tk.END, text=f"📁 {md5[:10]}… ({n}个文件, {fmt_size(size)})",
                                    values=("", "", "", ""), tags=("grp",), open=True)
                for i, (fid, fn, proj) in enumerate(rows):
                    # 默认：第一个(最早的)保留为主文件，其余勾选为待并入
                    node = tree.insert(pnode, tk.END, text=("☑ " if i > 0 else "☐ ") + fn,
                                       values=(fn, proj or '', fmt_size(size), fid))
                    if i > 0:
                        checked.add(node)

            def on_click(e):
                item = tree.identify_row(e.y)
                if not item:
                    return
                text = tree.item(item, "text")
                if text.startswith("☑ "):
                    tree.item(item, text="☐ " + text[2:])
                    checked.discard(item)
                elif text.startswith("☐ "):
                    tree.item(item, text="☑ " + text[2:])
                    checked.add(item)
            tree.bind("<Button-1>", on_click)

            def merge_dups():
                targets = []
                for node in checked:
                    vals = tree.item(node, "values")
                    if vals and vals[3]:
                        targets.append(vals[3])
                if not targets:
                    messagebox.showinfo("提示", "没有勾选要合并的文件")
                    return
                # 每组勾选的前一个(未勾选的)作为合并目标
                todo = []
                for child in tree.get_children():
                    kids = tree.get_children(child)
                    sel = [k for k in kids if k in checked]
                    keep = [k for k in kids if k not in checked]
                    if sel and keep:
                        tgt = tree.item(keep[0], "values")[3]
                        srcs = [tree.item(k, "values")[3] for k in sel]
                        todo.append((tgt, srcs))
                if not todo:
                    messagebox.showinfo("提示", "每组需要至少保留一个不勾选的文件作为目标")
                    return
                if not messagebox.askyesno("确认合并", f"将 {len(todo)} 组重复内容合并到各自主文件？\n(被合并文件的版本会并入主文件)"):
                    return
                for tgt, srcs in todo:
                    self.st.merge_files(tgt, srcs)
                self.all_projects = []
                self.update_db_status()
                self._refresh_table_async()
                messagebox.showinfo("完成", f"已合并 {len(todo)} 组")
                win.destroy()
            bf = ttk.Frame(t1)
            bf.pack(fill=tk.X, padx=8, pady=(0, 8))
            ttk.Button(bf, text="🔀 合并勾选的到主文件", style="Primary.TButton", command=merge_dups).pack(side=tk.LEFT)
            ttk.Label(bf, text="  勾选=要并入的副本，未勾选=保留的主文件", style="Muted.TLabel").pack(side=tk.LEFT, padx=8)

        # --- Tab2: 相似命名 ---
        t2 = ttk.Frame(nb)
        nb.add(t2, text=f"  相似命名 ({len(groups)}组)  ")
        if not groups:
            ttk.Label(t2, text="✅ 没有相似命名的文件组", style="Title.TLabel").pack(pady=40)
        else:
            ttk.Label(t2, text="同项目下疑似同一张图的多个文件：归一化名称相同（平面图.dwg / 平面图v2.dwg），\n"
                               "或批次号不同但图纸标题相同（L6-10第二次：某工程 vs L7-21第二次：某工程）。\n"
                               "如果它们其实是同一张图，选中副本后点「并入主文件」。",
                      style="Muted.TLabel").pack(anchor=tk.W, padx=8, pady=(8, 2))
            tf2 = ttk.Frame(t2)
            tf2.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
            cols2 = ("name", "size", "fid")
            tree2 = ttk.Treeview(tf2, columns=cols2, show="tree headings", selectmode="none")
            tree2.heading("#0", text="选择")
            tree2.column("#0", width=200)
            for c, t in zip(cols2, ["文件名", "当前版本大小", "file_id"]):
                tree2.heading(c, text=t)
            tree2.column("name", width=240)
            tree2.column("size", width=110, anchor=tk.E)
            tree2.column("fid", width=180)
            sb2 = ttk.Scrollbar(tf2, orient=tk.VERTICAL, command=tree2.yview)
            tree2.configure(yscrollcommand=sb2.set)
            tree2.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb2.pack(side=tk.RIGHT, fill=tk.Y)
            tree2.tag_configure("grp", background="#DBEAFE")
            checked2 = set()
            for proj, label, items in groups:
                pnode = tree2.insert("", tk.END, text=f"📁 [{proj}] {label} ({len(items)}个)",
                                     values=("", "", ""), tags=("grp",), open=True)
                for i, (fid, fn) in enumerate(items):
                    lv = self.st._latest_version(fid)
                    node = tree2.insert(pnode, tk.END, text=("☑ " if i > 0 else "☐ ") + fn,
                                        values=(fn, fmt_size(lv[4]) if lv and lv[4] else '', fid))
                    if i > 0:
                        checked2.add(node)

            def on_click2(e):
                item = tree2.identify_row(e.y)
                if not item:
                    return
                text = tree2.item(item, "text")
                if text.startswith("☑ "):
                    tree2.item(item, text="☐ " + text[2:])
                    checked2.discard(item)
                elif text.startswith("☐ "):
                    tree2.item(item, text="☑ " + text[2:])
                    checked2.add(item)
            tree2.bind("<Button-1>", on_click2)

            def merge_similar():
                todo = []
                for child in tree2.get_children():
                    kids = tree2.get_children(child)
                    sel = [k for k in kids if k in checked2]
                    keep = [k for k in kids if k not in checked2]
                    if sel and keep:
                        tgt = tree2.item(keep[0], "values")[2]
                        srcs = [tree2.item(k, "values")[2] for k in sel]
                        todo.append((tgt, srcs))
                if not todo:
                    messagebox.showinfo("提示", "每组需要至少保留一个不勾选的文件作为目标")
                    return
                if not messagebox.askyesno("确认合并", f"将 {len(todo)} 组相似文件合并？\n(被合并文件的版本会并入主文件，按时间排序)"):
                    return
                for tgt, srcs in todo:
                    self.st.merge_files(tgt, srcs)
                self.all_projects = []
                self.update_db_status()
                self._refresh_table_async()
                messagebox.showinfo("完成", f"已合并 {len(todo)} 组")
                win.destroy()
            bf2 = ttk.Frame(t2)
            bf2.pack(fill=tk.X, padx=8, pady=(0, 8))
            ttk.Button(bf2, text="🔀 并入主文件", style="Primary.TButton", command=merge_similar).pack(side=tk.LEFT)
            ttk.Label(bf2, text="  勾选=要并入的副本，未勾选=保留的主文件", style="Muted.TLabel").pack(side=tk.LEFT, padx=8)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_y() + 40
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    # ---------------- 删除 / 回收站 ----------------
    def delete_selected(self):
        items = self.tbl.selection()
        if not items:
            return
        if not messagebox.askyesno("确认", "确认删除选中记录？\n(软删除：内容保留在回收站，可恢复)"):
            return
        for iid in items:
            fid = self._fid_of(iid)
            if fid:
                self.st.delete_file(fid, purge=False)
        self.all_projects = []
        self.update_db_status()
        self._refresh_table_async()
        self.lbl_status.config(text=f"已移入回收站 {len(items)} 条（内容保留，可从回收站恢复）")

    def delete_project_dir(self, iid, proj_override=None):
        if proj_override is not None:
            proj = proj_override
        else:
            fid = self._fid_of(iid)
            if not fid:
                return
            proj = self.st.current_project(fid)
            if not proj:
                messagebox.showinfo("提示", "该文件没有项目信息。")
                return
        sub_prefix = proj + "\\"
        cnt = self.st.conn.execute(
            "SELECT COUNT(*) FROM files WHERE deleted=0 AND (project=? OR (project>=? AND project<?))",
            (proj, sub_prefix, sub_prefix + "\uffff")).fetchone()[0]
        if not messagebox.askyesno("确认删除目录", f"项目: {proj}\n共 {cnt} 个文件\n\n确定删除此目录下所有文件？\n(软删除，可从回收站恢复)"):
            return
        rows = self.st.conn.execute(
            "SELECT file_id FROM files WHERE deleted=0 AND (project=? OR (project>=? AND project<?))",
            (proj, sub_prefix, sub_prefix + "\uffff")).fetchall()
        for (fid,) in rows:
            self.st.delete_file(fid, purge=False)
        self.all_projects = []
        self.update_db_status()
        self._refresh_table_async()
        self.lbl_status.config(text=f"✅ 已删除目录 {proj} 共 {cnt} 个文件（回收站可恢复）")

    def restore_deleted(self):
        rows = self.st.deleted_list()
        if not rows:
            messagebox.showinfo("提示", "回收站是空的。")
            return
        win = tk.Toplevel(self.root)
        win.title(f"♻ 回收站 (共{len(rows)}条, 软删除内容保留)")
        win.geometry("860x560")
        win.transient(self.root)
        tf = ttk.Frame(win)
        tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        cols = ("filename", "project", "size", "time", "fid")
        tree = ttk.Treeview(tf, columns=cols, show="tree headings", selectmode="extended")
        tree.heading("#0", text="选")
        tree.column("#0", width=40)
        for c, t in zip(cols, ["文件名", "项目", "大小", "删除时间", "file_id"]):
            tree.heading(c, text=t)
        tree.column("filename", width=240)
        tree.column("project", width=260)
        tree.column("size", width=80, anchor=tk.E)
        tree.column("time", width=140)
        tree.column("fid", width=180)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        checked = set()
        for fid, fn, proj, size, dtime in rows:
            node = tree.insert("", tk.END, text="☑", values=(fn, proj or '', fmt_size(size) if size else '', dtime, fid))
            checked.add(node)

        def on_click(e):
            item = tree.identify_row(e.y)
            if not item:
                return
            text = tree.item(item, "text")
            if text == "☑":
                tree.item(item, text="☐")
                checked.discard(item)
            elif text == "☐":
                tree.item(item, text="☑")
                checked.add(item)
        tree.bind("<Button-1>", on_click)

        def do_restore():
            sel = [tree.item(n, "values")[4] for n in checked]
            if not sel:
                messagebox.showinfo("提示", "未勾选任何记录")
                return
            for fid in sel:
                self.st.restore_file(fid)
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
            messagebox.showinfo("完成", f"已恢复 {len(sel)} 个文件")
            win.destroy()

        def do_purge():
            sel = [tree.item(n, "values")[4] for n in checked]
            if not sel:
                messagebox.showinfo("提示", "未勾选任何记录")
                return
            if not messagebox.askyesno("彻底删除", f"将彻底删除 {len(sel)} 个文件的所有版本和内容，\n释放 BLOB 空间。此操作不可恢复！\n\n确认？"):
                return
            for fid in sel:
                self.st.delete_file(fid, purge=True)
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
            messagebox.showinfo("完成", f"已彻底删除 {len(sel)} 个文件")
            win.destroy()
        bf = ttk.Frame(win)
        bf.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(bf, text="♻ 恢复选中", style="Primary.TButton", command=do_restore).pack(side=tk.LEFT)
        ttk.Button(bf, text="🗑 彻底删除选中", style="Danger.TButton", command=do_purge).pack(side=tk.LEFT, padx=8)
        ttk.Button(bf, text="关闭", command=win.destroy).pack(side=tk.LEFT)
        ttk.Label(bf, text="  提示：彻底删除后执行 VACUUM 才能物理回收空间", style="Muted.TLabel").pack(side=tk.LEFT, padx=12)

    # ---------------- 磁盘同步 ----------------
    def _resolve_disk_path(self, root_dir, proj, filename=""):
        """数据库 project → 磁盘路径。
        project 可能是：① 去盘符完整路径(含根目录自身) ② 根目录起的相对路径(V1库) ③ 任意相对路径。
        取 root 路径与 project 路径的最长「后缀=前缀」匹配段剥除，三种情况都正确。"""
        root_dir = root_dir.replace("/", os.sep)
        drive, tail = os.path.splitdrive(root_dir)
        root_dir = drive + os.sep + tail.lstrip(os.sep) if drive else tail
        root_dir = root_dir.rstrip(os.sep) if not (drive and len(tail.lstrip(os.sep)) <= 1) else root_dir
        sub = proj.replace("\\", os.sep).replace("/", os.sep) if proj else ""
        if sub:
            root_parts = [p for p in root_dir.split(os.sep) if p]
            sub_parts = [p for p in sub.split(os.sep) if p]
            for k in range(min(len(root_parts), len(sub_parts)), 0, -1):
                if sub_parts[:k] == root_parts[-k:]:
                    sub = os.sep.join(sub_parts[k:])
                    break
        disk_dir = os.path.join(root_dir, sub) if sub else root_dir
        if filename:
            return os.path.join(disk_dir, filename)
        return disk_dir

    def _auto_find_root_dir(self, proj, filename=""):
        if not proj:
            return None
        first_part = proj.split("\\")[0]
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(512)
            n = ctypes.windll.kernel32.GetLogicalDriveStringsW(512, buf)
            drives = [buf[i:i + 2] + os.sep for i in range(0, n, 4)]
        except Exception:
            return None
        for drive in drives:
            if os.path.isdir(os.path.join(drive, first_part)):
                full_dir = os.path.join(drive, proj.replace("\\", os.sep))
                if os.path.isdir(full_dir):
                    if filename:
                        if os.path.isfile(os.path.join(full_dir, filename)):
                            return drive.rstrip(os.sep)
                    else:
                        return drive.rstrip(os.sep)
        return None

    def _smart_match_path(self, proj, filename, db_md5):
        """智能路径匹配：缓存→已配置root_dir→盘符搜索+文件存在性验证。
        返回 MatchResult(status, drive, disk_path)。仅执行只读检查。
        缓存以 proj 为 key 存 (status, drive)，disk_path 每次用当前 filename 重建。"""
        try:
            if not proj:
                return MatchResult(MatchStatus.NO_MATCH, "", "")
            if proj in self._match_cache:
                cached_status, cached_drive = self._match_cache[proj]
                if cached_status == MatchStatus.NO_MATCH:
                    return MatchResult(MatchStatus.NO_MATCH, "", "")
                return MatchResult(cached_status, cached_drive,
                                   self._resolve_disk_path(cached_drive, proj, filename))
            cfg = self._load_sync_config()
            root_dir = cfg.get("root_dir", "").rstrip("\\/")
            if root_dir:
                disk_path = self._resolve_disk_path(root_dir, proj, filename)
                if os.path.isfile(disk_path):
                    self._match_cache[proj] = (MatchStatus.CONFIGURED_VALID, root_dir)
                    return MatchResult(MatchStatus.CONFIGURED_VALID, root_dir, disk_path)
            auto = self._auto_find_root_dir(proj, filename=filename)
            if auto:
                self._match_cache[proj] = (MatchStatus.SMART_MATCHED, auto)
                return MatchResult(MatchStatus.SMART_MATCHED, auto,
                                   self._resolve_disk_path(auto, proj, filename))
            self._match_cache[proj] = (MatchStatus.NO_MATCH, "")
            return MatchResult(MatchStatus.NO_MATCH, "", "")
        except Exception:
            self._match_cache[proj] = (MatchStatus.NO_MATCH, "")
            return MatchResult(MatchStatus.NO_MATCH, "", "")

    def _invalidate_cache(self, proj=""):
        if proj:
            self._match_cache.pop(proj, None)
        else:
            self._match_cache.clear()

    def _ensure_root_dir(self, proj):
        cfg = self._load_sync_config()
        root_dir = cfg.get("root_dir", "").rstrip("\\/")
        if root_dir and os.path.isdir(self._resolve_disk_path(root_dir, proj)):
            return root_dir
        auto = self._auto_find_root_dir(proj)
        if auto:
            if messagebox.askyesno("自动匹配路径", f"原配置路径不存在，已自动搜索到:\n{auto}\n\n是否使用此路径并保存?"):
                cfg["root_dir"] = auto
                self._save_sync_config(cfg)
                self.lbl_status.config(text=f"✅ 自动匹配源根目录: {auto}")
                return auto

        return None


    def _load_sync_config(self):
        cfg_path = os.path.join(os.path.dirname(self.dbpath), "sync_config.json")
        try:
            import json
            with open(cfg_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {"root_dir": "", "sync_dir": ""}

    def _save_sync_config(self, cfg):
        cfg_path = os.path.join(os.path.dirname(self.dbpath), "sync_config.json")
        try:
            import json
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _open_disk_folder_by_iid(self, iid):
        fid = self._fid_of(iid)
        if not fid:
            return
        proj = self.st.current_project(fid)
        if not proj:
            messagebox.showinfo("提示", "该文件没有项目信息。")
            return
        self._open_disk_folder_by_path(proj)

    def _open_disk_folder_by_path(self, proj):
        if not proj:
            messagebox.showinfo("提示", "没有项目路径信息。")
            return
        cfg = self._load_sync_config()
        root_dir = cfg.get("root_dir", "").rstrip("\\/")
        disk_dir = None
        if root_dir and os.path.isdir(self._resolve_disk_path(root_dir, proj)):
            disk_dir = self._resolve_disk_path(root_dir, proj)
        else:
            auto = self._auto_find_root_dir(proj)
            if auto:
                disk_dir = self._resolve_disk_path(auto, proj)
        if not disk_dir:
            messagebox.showinfo("提示", f"该文件在磁盘上不存在，可从数据库提取（双击文件即可）:\n{proj}")
            return
        if not os.path.isdir(disk_dir):
            if messagebox.askyesno("目录不存在", f"磁盘目录不存在:\n{disk_dir}\n\n是否创建该目录？"):
                try:
                    os.makedirs(disk_dir, exist_ok=True)
                except Exception as e:
                    messagebox.showerror("创建失败", str(e))
                    return
            else:
                return
        try:
            os.startfile(disk_dir)
            self.lbl_status.config(text=f"已打开: {disk_dir}")
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def _project_for_disk_file(self, root_dir, fpath):
        """磁盘文件 → 数据库 project（兼容 V1 库 project 含根目录名的情况）"""
        rel = os.path.relpath(os.path.dirname(fpath), root_dir).replace('/', os.sep)
        if rel.startswith('..'):
            return project_of(fpath)
        fn = os.path.basename(fpath)
        if rel == '.':
            return ''
        alt = os.path.basename(root_dir.rstrip('\\/')) + '\\' + rel
        if self.st.conn.execute(
                "SELECT 1 FROM files WHERE deleted=0 AND project=? AND filename=?", (rel, fn)).fetchone():
            return rel
        if self.st.conn.execute(
                "SELECT 1 FROM files WHERE deleted=0 AND project=? AND filename=?", (alt, fn)).fetchone():
            return alt
        return rel

    def sync_dir_from_disk(self, iid, proj_override=None):
        if proj_override is not None:
            proj = proj_override
        else:
            fid = self._fid_of(iid)
            if not fid:
                return
            proj = self.st.current_project(fid) or ''
        root_dir = self._ensure_root_dir(proj)
        if not root_dir:
            return
        disk_dir = self._resolve_disk_path(root_dir, proj)
        if not os.path.isdir(disk_dir):
            messagebox.showwarning("提示", f"磁盘目录不存在:\n{disk_dir}")
            return
        db_rows = self.st.conn.execute(
            "SELECT f.file_id, f.filename, v.md5_hash FROM files f JOIN versions v ON v.version_id=f.current_version_id "
            "WHERE f.deleted=0 AND f.project=?", (proj,)).fetchall()
        db_map = {row[1]: (row[0], row[2]) for row in db_rows}
        disk_files = [f for f in os.listdir(disk_dir)
                      if os.path.splitext(f)[1].lower() in CAD_EXTS and os.path.isfile(os.path.join(disk_dir, f))]
        if not disk_files:
            messagebox.showinfo("提示", f"磁盘目录无CAD文件:\n{disk_dir}")
            return
        to_update = []
        for fn in disk_files:
            fpath = os.path.join(disk_dir, fn)
            try:
                with open(fpath, 'rb') as fp:
                    raw = fp.read()
                file_md5 = md5_of(raw)
            except Exception:
                continue
            if fn in db_map:
                did2, db_md5 = db_map[fn]
                if file_md5 != db_md5:
                    to_update.append((did2, fn, fpath))
            else:
                to_update.append((None, fn, fpath))
        if not to_update:
            messagebox.showinfo("提示", f"目录 {proj} 无差异，所有文件已是最新")
            return
        win = tk.Toplevel(self.root)
        win.title(f"📥 从磁盘同步 - 勾选要同步的文件")
        win.geometry("600x450")
        win.transient(self.root)
        f = ttk.Frame(win)
        f.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)
        ttk.Label(f, text=f"目录: {proj}", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(f, text=f"磁盘: {disk_dir}  |  共 {len(to_update)} 个有差异文件（入库时自动识别 新文件/修改/改名）",
                  style="Muted.TLabel").pack(anchor=tk.W, pady=(2, 8))
        select_bar = ttk.Frame(f)
        select_bar.pack(fill=tk.X, pady=(0, 2))

        def toggle_all():
            all_nodes = tree.get_children()
            if all(node in checked for node in all_nodes):
                for node in all_nodes:
                    text = tree.item(node, "text")
                    if text.startswith("☑ "):
                        tree.item(node, text="☐ " + text[2:])
                checked.clear()
                btn_toggle.config(text="☑ 全选")
            else:
                for node in all_nodes:
                    text = tree.item(node, "text")
                    if text.startswith("☐ "):
                        tree.item(node, text="☑ " + text[2:])
                    checked.add(node)
                btn_toggle.config(text="☐ 取消全选")

        btn_toggle = ttk.Button(select_bar, text="☑ 全选", command=toggle_all)
        btn_toggle.pack(side=tk.LEFT)
        ttk.Label(select_bar, text="（点击文件名可单独勾选/取消）", style="Muted.TLabel").pack(side=tk.LEFT, padx=8)
        tf = ttk.Frame(f)
        tf.pack(fill=tk.BOTH, expand=True, pady=4)
        tree = ttk.Treeview(tf, columns=("status",), show="tree headings", selectmode="none")
        tree.heading("#0", text="文件名 (点击勾选/取消)")
        tree.column("#0", width=380)
        tree.heading("status", text="操作")
        tree.column("status", width=80, anchor=tk.CENTER)
        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        checked = set()
        for idx, (did2, fn, fpath) in enumerate(to_update):
            status = "更新" if did2 else "新增"
            node = tree.insert("", tk.END, text="☑ " + fn, values=(status,))
            checked.add(node)

        def on_tree_click(event):
            item = tree.identify_row(event.y)
            if not item:
                return
            text = tree.item(item, "text")
            if text.startswith("☑ "):
                tree.item(item, text="☐ " + text[2:])
                checked.discard(item)
            elif text.startswith("☐ "):
                tree.item(item, text="☑ " + text[2:])
                checked.add(item)
        tree.bind("<Button-1>", on_tree_click)

        def do_sync():
            selected = [to_update[i] for i, node in enumerate(tree.get_children()) if node in checked]
            if not selected:
                messagebox.showwarning("提示", "未勾选任何文件")
                return
            win.destroy()
            updated = 0
            added = 0
            for did2, fn, fpath in selected:
                try:
                    fproj = self._project_for_disk_file(root_dir, fpath)
                    r = self.st.add_file(fpath, note='从磁盘同步', project=fproj)
                    if r.get('action') == 'new-version':
                        updated += 1
                    elif r.get('action') == 'new-file':
                        added += 1
                    elif r.get('action') == 'rename':
                        updated += 1
                except Exception:
                    pass
            self.lbl_status.config(text=f"✅ 从磁盘同步: 新版本{updated} 新增{added} | 目录:{proj}")
            self.all_projects = []
            self.update_db_status()
            self._refresh_table_async()
        btn_frame = ttk.Frame(f)
        btn_frame.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn_frame, text="✅ 确认同步", style="Primary.TButton", command=do_sync).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="取消", command=win.destroy).pack(side=tk.LEFT, padx=8)

    def sync_dir_to_disk(self, iid, proj_override=None):
        if proj_override is not None:
            proj = proj_override
        else:
            fid = self._fid_of(iid)
            if not fid:
                return
            proj = self.st.current_project(fid) or ''
        root_dir = self._ensure_root_dir(proj)
        if not root_dir:
            return
        disk_dir = self._resolve_disk_path(root_dir, proj)
        db_rows = self.st.conn.execute(
            "SELECT f.file_id, f.filename, v.md5_hash FROM files f JOIN versions v ON v.version_id=f.current_version_id "
            "WHERE f.deleted=0 AND f.project=?", (proj,)).fetchall()
        if not db_rows:
            messagebox.showinfo("提示", f"数据库中无此目录记录: {proj}")
            return
        to_write = []
        for fid, fn, db_md5 in db_rows:
            target_path = os.path.join(disk_dir, fn)
            need_write = True
            if os.path.exists(target_path):
                try:
                    with open(target_path, 'rb') as tfp:
                        if md5_of(tfp.read()) == db_md5:
                            need_write = False
                except Exception:
                    pass
            if need_write:
                to_write.append((target_path, fid, fn))
        if not to_write:
            messagebox.showinfo("提示", f"目录 {proj} 无差异，磁盘文件已是最新")
            return
        names = "\n".join(f"  • {w[2]}" for w in to_write[:20])
        if len(to_write) > 20:
            names += f"\n  ... 还有 {len(to_write)-20} 个"
        if not messagebox.askyesno("同步到磁盘", f"目录: {proj}\n磁盘: {disk_dir}\n\n以下 {len(to_write)} 个文件将写入磁盘:\n{names}\n\n确认同步?"):
            return
        written = 0
        fail = 0
        for target_path, fid, fn in to_write:
            try:
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                self.st.export(fid, None, target_path)
                written += 1
            except Exception:
                fail += 1
        self.lbl_status.config(text=f"✅ 同步到磁盘: 写入{written} 失败{fail} | 目录:{proj}")

    def show_sync_settings(self):
        cfg = self._load_sync_config()
        win = tk.Toplevel(self.root)
        win.title("⚙ 同步路径设置")
        win.geometry("560x260")
        win.transient(self.root)
        win.resizable(False, False)
        f = ttk.Frame(win)
        f.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)
        ttk.Label(f, text="同步路径设置", style="Title.TLabel").pack(anchor=tk.W, pady=(0, 8))
        ttk.Label(f, text="更新回库/同步时，修改的文件会同时写入以下路径\n(路径 + 项目目录 + 文件名 = 完整路径)",
                  style="Muted.TLabel").pack(anchor=tk.W, pady=(0, 8))
        frame1 = ttk.Frame(f)
        frame1.pack(fill=tk.X, pady=4)
        ttk.Label(frame1, text="源根目录:").pack(side=tk.LEFT)
        var_root = tk.StringVar(value=cfg.get("root_dir", ""))
        ttk.Entry(frame1, textvariable=var_root).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        def browse_root():
            d = filedialog.askdirectory(title="选择源根目录")
            if d:
                var_root.set(d)
        ttk.Button(frame1, text="📂", command=browse_root).pack(side=tk.LEFT)
        frame2 = ttk.Frame(f)
        frame2.pack(fill=tk.X, pady=4)
        ttk.Label(frame2, text="同步到:  ").pack(side=tk.LEFT)
        var_sync = tk.StringVar(value=cfg.get("sync_dir", ""))
        ttk.Entry(frame2, textvariable=var_sync).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        def browse_sync():
            d = filedialog.askdirectory(title="选择同步目标文件夹")
            if d:
                var_sync.set(d)
        ttk.Button(frame2, text="📂", command=browse_sync).pack(side=tk.LEFT)
        btn_frame = ttk.Frame(f)
        btn_frame.pack(fill=tk.X, pady=(16, 0))

        def save():
            self._save_sync_config({"root_dir": var_root.get().strip().rstrip("\\/"),
                                    "sync_dir": var_sync.get().strip()})
            self._invalidate_cache()
            self.lbl_status.config(text="✅ 同步路径已保存")
            win.destroy()
        ttk.Button(btn_frame, text="💾 保存", style="Primary.TButton", command=save).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack(side=tk.LEFT, padx=8)

    def show_sync_dialog(self):
        if not self.st:
            return
        cfg = self._load_sync_config()
        win = tk.Toplevel(self.root)
        win.title("🔄 差异同步 (仅更新有修改的文件)")
        win.geometry("640x540")
        win.transient(self.root)
        win.resizable(False, False)
        f = ttk.Frame(win)
        f.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)
        ttk.Label(f, text="差异同步 — 只同步有修改的文件", style="Title.TLabel").pack(anchor=tk.W, pady=(0, 8))
        ttk.Label(f, text="数据库中 project 是去盘符的相对路径，\n源根目录 + project + 文件名 = 磁盘完整路径\n入库时自动识别：新文件 / 修改(增量) / 改名",
                  style="Muted.TLabel").pack(anchor=tk.W, pady=(0, 8))
        src_frame = ttk.Frame(f)
        src_frame.pack(fill=tk.X, pady=4)
        ttk.Label(src_frame, text="源根目录:").pack(side=tk.LEFT)
        var_root = tk.StringVar(value=cfg.get("root_dir", ""))
        ttk.Entry(src_frame, textvariable=var_root).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        def browse_root():
            d = filedialog.askdirectory(title="选择源根目录 (如 D:\\)")
            if d:
                var_root.set(d)
        ttk.Button(src_frame, text="📂", command=browse_root).pack(side=tk.LEFT)
        sync_frame = ttk.Frame(f)
        sync_frame.pack(fill=tk.X, pady=4)
        ttk.Label(sync_frame, text="同步到:  ").pack(side=tk.LEFT)
        var_sync = tk.StringVar(value=cfg.get("sync_dir", ""))
        ttk.Entry(sync_frame, textvariable=var_sync).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        def browse_sync():
            d = filedialog.askdirectory(title="选择同步目标文件夹")
            if d:
                var_sync.set(d)
        ttk.Button(sync_frame, text="📂", command=browse_sync).pack(side=tk.LEFT)
        ttk.Label(f, text="同步方向:", style="Muted.TLabel").pack(anchor=tk.W, pady=(12, 4))
        var_dir_sync = tk.IntVar(value=2)
        dirs_frame = ttk.Frame(f)
        dirs_frame.pack(fill=tk.X, pady=2)
        ttk.Radiobutton(dirs_frame, text="📁→🗄 回库 (磁盘文件更新到数据库, 自动版本化)", variable=var_dir_sync, value=2).pack(anchor=tk.W)
        ttk.Radiobutton(dirs_frame, text="🗄→📁 导出 (数据库更新到磁盘)", variable=var_dir_sync, value=1).pack(anchor=tk.W)
        ttk.Radiobutton(dirs_frame, text="🔄 双向 (先回库再导出)", variable=var_dir_sync, value=0).pack(anchor=tk.W)
        result_label = ttk.Label(f, text="", style="Muted.TLabel", wraplength=580)
        result_label.pack(anchor=tk.W, pady=(8, 0))
        progress_label = ttk.Label(f, text="", style="Muted.TLabel")
        progress_label.pack(anchor=tk.W)
        notfound_text = tk.Text(f, height=5, state=tk.DISABLED, font=("Microsoft YaHei", 8), wrap=tk.WORD)
        notfound_text.pack(fill=tk.X, pady=(4, 0))

        def start_sync():
            root_dir = var_root.get().strip().rstrip("\\/")
            sync_dir = var_sync.get().strip()
            direction = var_dir_sync.get()
            if not root_dir or not os.path.isdir(root_dir):
                messagebox.showwarning("提示", "请设置有效的源根目录")
                return
            if not sync_dir or not os.path.isdir(sync_dir):
                messagebox.showwarning("提示", "请设置有效的同步目标文件夹")
                return
            self._save_sync_config({"root_dir": root_dir, "sync_dir": sync_dir})
            self._invalidate_cache()
            start_btn.config(state=tk.DISABLED)
            progress_label.config(text="正在分析差异...")
            result_label.config(text="")
            notfound_text.config(state=tk.NORMAL)
            notfound_text.delete("1.0", tk.END)
            notfound_text.config(state=tk.DISABLED)

            def worker():
                stats, notfound = self._do_sync(root_dir, sync_dir, direction,
                                                lambda msg: self.root.after(0, lambda: progress_label.config(text=msg)))

                def done():
                    progress_label.config(text="")
                    parts = []
                    if stats[0] > 0:
                        parts.append(f"回库{stats[0]}")
                    if stats[1] > 0:
                        parts.append(f"导出{stats[1]}")
                    if stats[2] > 0:
                        parts.append(f"跳过{stats[2]}")
                    if stats[3] > 0:
                        parts.append(f"未找到{stats[3]}")
                    result_label.config(text="✅ 同步完成: " + " | ".join(parts) if parts else "✅ 无差异",
                                        style="Status.TLabel")
                    if notfound:
                        notfound_text.config(state=tk.NORMAL)
                        notfound_text.insert("1.0", f"以下 {len(notfound)} 个文件在磁盘上未找到:\n" + "\n".join(notfound[:50]))
                        if len(notfound) > 50:
                            notfound_text.insert(tk.END, f"\n... 还有 {len(notfound)-50} 个")
                        notfound_text.config(state=tk.DISABLED)
                    start_btn.config(state=tk.NORMAL)
                    self.all_projects = []
                    self.update_db_status()
                    self._refresh_table_async()
                self.root.after(0, done)
            threading.Thread(target=worker, daemon=True).start()
        btn_frame = ttk.Frame(f)
        btn_frame.pack(fill=tk.X, pady=(16, 0))
        start_btn = ttk.Button(btn_frame, text="🔄 开始差异同步", style="Primary.TButton", command=start_sync)
        start_btn.pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack(side=tk.LEFT, padx=8)

    def _do_sync(self, root_dir, sync_dir, direction, progress_cb):
        to_db = 0
        to_folder = 0
        skipped = 0
        notfound_count = 0
        notfound = []
        rows = self.st.conn.execute(
            "SELECT f.file_id, f.filename, f.project, v.md5_hash FROM files f "
            "JOIN versions v ON v.version_id=f.current_version_id WHERE f.deleted=0 ORDER BY f.created_time").fetchall()
        total = len(rows)
        if direction in (2, 0):
            progress_cb(f"回库: 检查 {total} 个文件...")
            for i, (fid, fn, proj, db_md5) in enumerate(rows):
                src_path = self._resolve_disk_path(root_dir, proj, fn)
                if not os.path.exists(src_path):
                    notfound_count += 1
                    notfound.append(f"{proj}\\{fn}" if proj else fn)
                    if i % 100 == 0:
                        progress_cb(f"回库: {i}/{total}...")
                    continue
                try:
                    with open(src_path, 'rb') as fp:
                        raw = fp.read()
                except Exception:
                    continue
                if md5_of(raw) == db_md5:
                    skipped += 1
                else:
                    try:
                        fproj = self._project_for_disk_file(root_dir, src_path)
                        r = self.st.add_file(src_path, note='差异同步回库', project=fproj)
                        if r.get('action') in ('new-version', 'new-file'):
                            to_db += 1
                    except Exception:
                        pass
                if i % 100 == 0:
                    progress_cb(f"回库: {i}/{total} (更新{to_db} 跳过{skipped} 未找到{notfound_count})")
            progress_cb(f"回库完成: 更新{to_db} 跳过{skipped} 未找到{notfound_count}")
        if direction in (1, 0):
            progress_cb(f"导出: 检查 {total} 个文件...")
            for i, (fid, fn, proj, db_md5) in enumerate(rows):
                target_path = self._resolve_disk_path(sync_dir, proj, fn)
                need_write = True
                if os.path.exists(target_path):
                    try:
                        with open(target_path, 'rb') as tfp:
                            if md5_of(tfp.read()) == db_md5:
                                need_write = False
                                skipped += 1
                    except Exception:
                        pass
                if need_write:
                    try:
                        self.st.export(fid, None, target_path)
                        to_folder += 1
                    except Exception:
                        pass
                if i % 100 == 0:
                    progress_cb(f"导出: {i}/{total} (写出{to_folder} 跳过{skipped})")
            progress_cb(f"导出完成: 写出{to_folder} 跳过{skipped}")
        return (to_db, to_folder, skipped, notfound_count), notfound

    # ---------------- VACUUM / 数据库 ----------------
    def vacuum_db(self):
        if not self.st or not os.path.exists(self.dbpath):
            return
        before = os.path.getsize(self.dbpath)
        if not messagebox.askyesno("VACUUM 数据库压缩",
                                   f"当前数据库: {fmt_size(before)}\n\nVACUUM将整理碎片回收空间，\n大数据库可能需要数分钟，期间不可操作。\n\n确认执行?"):
            return
        self.lbl_status.config(text="⏳ 正在VACUUM压缩数据库，请稍候...")
        self.root.update()

        def worker():
            try:
                self.st.close()
                self.st = None
                conn = sqlite3.connect(self.dbpath, timeout=30)
                conn.execute("PRAGMA busy_timeout=10000")
                conn.execute("VACUUM")
                conn.close()
                after = os.path.getsize(self.dbpath)
                self.st = Store(self.dbpath)

                def done():
                    saved = before - after
                    self.lbl_status.config(
                        text=f"✅ VACUUM完成: {fmt_size(before)} → {fmt_size(after)} (回收{fmt_size(saved)})")
                    self.update_db_status()
                    self._refresh_table_async()
                self.root.after(0, done)
            except Exception as e:
                try:
                    self.st = Store(self.dbpath)
                except Exception:
                    pass
                self.root.after(0, lambda: self.lbl_status.config(text=f"❌ VACUUM失败: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def browse_db(self):
        p = filedialog.askopenfilename(title="选择数据库", filetypes=[("SQLite", "*.db")])
        if p:
            self.dbpath = p
            self.var_db.set(p)
            self.open_db()
            self.update_db_status()
            self._refresh_table_async()

    def new_db(self):
        p = filedialog.asksaveasfilename(title="新建数据库", filetypes=[("SQLite", "*.db")], defaultextension=".db")
        if p:
            self.dbpath = p
            self.var_db.set(p)
            self.open_db()
            self.update_db_status()


if __name__ == '__main__':
    _singleton_mutex = None

    def _check_single_instance():
        """Windows 命名互斥锁单实例检查。
        若已有实例运行，尝试将其窗口置前后退出；返回 True 表示可继续。"""
        global _singleton_mutex
        if sys.platform != 'win32':
            return True
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mutex_name = "Global\\CADDrawingStorageV2_SingleInstance"
        _singleton_mutex = kernel32.CreateMutexW(None, False, mutex_name)
        if kernel32.GetLastError() != 183:
            return True
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, "CAD图纸存储器 V2")
            if hwnd:
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        try:
            tmp = tk.Tk(); tmp.withdraw()
            messagebox.showinfo("提示", "CAD图纸存储器已在运行，已为您显示已有窗口。")
            tmp.destroy()
        except Exception:
            pass
        return False

    def _main():
        if len(sys.argv) > 1:
            from cad_core import cli_main
            if cli_main(sys.argv):
                return
        if not _check_single_instance():
            return
        try:
            if HAS_DND:
                root = TkinterDnD.Tk()
            else:
                root = tk.Tk()
        except Exception:
            return
        root.option_add("*font", ("Microsoft YaHei", 9))
        try:
            App(root)
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                from tkinter import messagebox as mb
                mb.showerror("启动错误", f"程序初始化失败:\n{e}")
            except Exception:
                pass
            return
        root.mainloop()
    _main()
