# CAD 图纸存储器 V2

本地 CAD 图纸归档工具：把项目里散落的 dwg/dxf/dwt/pdf/lsp 等文件按「一张图一个身份」入库，支持版本链、增量存储、内容去重和回收站，全部存在一个 SQLite 文件里，不依赖任何服务端。

界面用 tkinter，单文件可执行。

## 存储模型（`cad_core.py`）

三层结构：

```
files(逻辑文件 GUID) → versions(版本链) → contents(内容寻址, MD5 全局去重)
```

- **文件单一性**：改名、换版本都不会分裂身份，一个 GUID 始终对应同一张图
- **自动身份识别**：精确同名 → 内容命中（改名未改内容）→ 相似命名（改名又改内容）
  - 相似命名支持「批次号不同但图纸标题相同」的模糊匹配（如 `L6-10第二次：某工程` vs `L7-21第二次：某工程`），相似度 ≥90% 时弹窗让用户确认，绝不静默合并
- **增量存储**：自研纯 Python 二进制差量引擎（CDD2），按门槛择优，周期性落全量快照
- **软删除**：删除进回收站、内容保留可恢复，彻底删除才回收 BLOB
- **V1 迁移**：按 MD5 去重 contents，按 (project, filename) 合并成版本链，保留备份表

## 直接使用

下载 `release/CAD图纸存储器V2-win64.zip`，解压后运行：

```
CAD图纸存储器V2\CAD图纸存储器V2.exe
```

- Windows x64，onedir 打包（含 `_internal`，启动不做临时解包，需整目录解压后运行）
- 首次运行会在 exe 同目录生成 `CAD图纸库.db`；数据库不入库、随用随生成

## 源码运行

```bash
pip install pillow pystray tkinterdnd2
python CAD图纸存储器v2.py
```

拖拽文件或文件夹进窗口 → 自动识别身份 → 版本化入库 → 浏览 / 搜索 / 打开 / 导出 / 回滚任意版本。

## CLI（直接用存储引擎）

```bash
python cad_core.py migrate <v1.db>            # 迁移旧库（原地，保留备份表）
python cad_core.py add <文件或目录...>         # 入库，自动身份识别
python cad_core.py list [--project X] [--kw 关键字] [--versions] [--deleted]
python cad_core.py info <file_id>             # 文件详情 + 版本链
```

## 打包

```bash
pyinstaller CAD图纸存储器v2.spec
```

onedir 模式，产物在 `dist/CAD图纸存储器V2/`。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `CAD图纸存储器v2.py` | 主程序（tkinter 界面 + 入库/浏览/版本选择/回收站） |
| `cad_core.py` | 存储引擎（GUID 身份、版本链、CDD2 差量、去重、迁移），也可当 CLI 用 |
| `CAD图纸存储器v2.spec` | PyInstaller 打包配置 |
| `架构分析与改造方案.md` | V1→V2 的设计推导与取舍记录 |
| `test_*.py` | 各功能点的验证脚本（入库识别、去重、版本选择器、单实例、启动耗时等） |
| `release/` | 已打包的 Windows 程序（zip，不含数据库） |

## 说明

- 数据库文件名 `CAD图纸库.db`，SQLite + WAL，运行时会伴随 `-wal`/`-shm` 文件，属正常现象，拷贝库时请一并带走或先退出程序。
- 差量引擎为纯 Python 实现，零第三方依赖，不调用外部压缩工具。
