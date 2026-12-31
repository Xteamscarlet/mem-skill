# -*- coding: utf-8 -*-
"""
项目记忆检索 —— 混合检索（BM25 稀疏打分 + 结构加权 + 别名扩展 + 续块合并）

可移植：不假设目录名、不假设专题文件名。用法见 --help。
  python mem_search.py "关键词"                    # 自动发现当前项目的 memory 目录
  python mem_search.py "关键词" --mem D:/x/.workbuddy/memory
  python mem_search.py --rebuild                   # 重建（逐日日志永不入索引）
  python mem_search.py --stats

打分（2026-12-24 由「非标准 tf-idf 余弦」改为 BM25）：
  原版 idf 在查询侧与文档侧各乘一次（等于 idf²），文档范数用 SUM(tf) 开方，
  长短块归一化不一致、稀有词被过度放大；BM25 的 tf 饱和 + 长度归一化直接修掉这两点。
  查询侧保留词类权重：a: 精确符号 > w: 整词 > b: bigram > c: 单字。
  结构加成照旧：标题 ×1.6 / 标签 ×1.25 / 文件名 ×1.15；多关键词首现跨度 ≤300 字再 ×1.12。

自愈：meta 表记 schema 版本 + 标签/别名指纹，任一变化 → 检索时自动全量重建；
      md 的 mtime/新增/删除变化 → 检索时自动增量更新（无需手动 --rebuild）。

续块：超长块二次切出的「（续N）」命中时，父块与全部续块按同标题合并为一个结果，
     不再出现「单命中续块、上下文残缺」的孤儿命中。
超长合并块降权：合并的续块越多，组分数按 1/(1+MERGE_DECAY_K*续块数) 乘性降权（下限 MERGE_MIN_FACTOR），
     防止大段标题泛匹配、多块堆 tf 把精准短块挤出 top；降权后按组重排再取 top-k。

jieba：可选依赖。装了用真分词（长中文串切词补 w: 项），没装回退 bigram 伪分词，
     零依赖可移植性不变。

@修改记录
  2026-11-16 | DeepSeek-V4.1-Flash | WorkBuddy | 新建：按 ## 切块 + tf-idf 稀疏向量检索
  2026-11-16 | DeepSeek-V4.1-Flash | WorkBuddy | 改为可移植：--mem 自动发现、外挂 mem_tags.json、
                                                   可选索引日志、超长块二次切分、别名外挂
  2026-11-16 | DeepSeek-V4.1-Flash | WorkBuddy | 去掉 --include-logs 开关：逐日日志永不入索引
  2026-12-24 | Xing4.1-Preview | WorkBuddy | BM25 打分替换非标准余弦；schema/tags 指纹自动重建；
                                       续块按父标题合并；--file 打分前预过滤；多命中 snippet；
                                       jieba 可选分词；多关键词邻近加成
  2026-12-31 | qwen4-max | WorkBuddy | 对齐超长合并块降权（1/(1+0.12*n)、下限 0.5、降权后按组重排）；
                                       内置标签/别名外置 mem_tags.json/mem_alias.json（脚本零项目专名）；SCHEMA_VERSION 升 4
  2026-12-31 | qwen4-max | WorkBuddy | doclen 落 chunk 表（schema5）消掉每查询全倒排聚合，avgdl 仅统计 doclen>0 保旧域；
                                       修复 mtime 增量自愈死代码（search 比对 manifest 与磁盘 md，变化即增量更新）
  2026-12-31 | qwen4-max | WorkBuddy | 新增查询算子 parse_query（短语 "..." / 排除 -词 / OR，引号感知切组）；
                                        search 多组打分（每组 qraw 多重集）+ 父组聚合短语/排除过滤 + 组内 decay 后跨组 max；
                                        CLI parse_known_args 回收裸 -词；mtime glob→stat 间文件被删 FileNotFoundError 硬化
  2026-12-31 | qwen4-max | WorkBuddy | 连接复用缓存（_CONN/close_connections/atexit）+ schema_version 命中跳过 init_schema；
                                       移除重复 conn.close() 与冗余 init_schema；posting/chunk 改 _in_chunks(900) 批量 IN 消 N+1
  2026-12-31 | qwen4-max | WorkBuddy | 归一化预计算（schema6）：chunk 落三小写域列 body_ns/body_fl/body_low
                                       （先 lower 再归一化），父组聚合改小写域拼接、_group_passes 改五参、邻近加成用存储 body_low
  2026-12-31 | qwen4-max | WorkBuddy | T2 自清：删 h_real 第 6 参与 _fix_blank_heading（search 中不可达的死代码）；
                                       删 HEADING_FALLBACK/stored_heading 占位往返（简报/plan/spec 均未要求，且 BASE 的
                                       heading 空串口径已与冻结参照逐字一致）；split_chunks/build/标题加成回到 BASE 语义；注释如实
  2026-12-31 | qwen4-max | WorkBuddy | T2 评审 Minor：重建提示提为常量 REBUILD_NOTICE；本块新增行缩进对齐邻行；
                                       connect() 缓存未命中时 PRAGMA 查 chunk 缺列 → DROP 三表 + init_schema 自愈
"""

import argparse
import atexit
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# jieba 可选：装了用真分词，没装回退现有伪分词（保持零依赖可移植）
try:
    import jieba
    jieba.setLogLevel(60)
    HAVE_JIEBA = True
except Exception:
    HAVE_JIEBA = False

HERE = Path(__file__).resolve().parent
LOG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
MAX_CHUNK = 1800  # 单块字符上限，超长按行二次切分（行号仍准确）
DB_OVERRIDE = None  # 由 --db 设置；非空时索引写到该路径
SCHEMA_VERSION = "6"  # 打分/分词/指纹逻辑变更时 +1；旧库检索时自动重建（6=chunk 三小写域列）
REBUILD_NOTICE = "⚠️ 索引结构或标签/别名已变更，自动全量重建索引……"  # 重建提示（版本/指纹变更与缺列自愈共用）；测试引用本常量
NORM_COLUMNS = ("body_ns", "body_fl", "body_low")  # schema6 落 chunk 的三小写域列（缺列自愈的检查对象）
K1, B = 1.5, 0.75  # BM25 参数（tf 饱和 + 长度归一化）
PROX_SPAN, PROX_BONUS = 300, 1.12  # 多关键词首现跨度 ≤300 字 → 乘性加成
MERGE_DECAY_K, MERGE_MIN_FACTOR = 0.12, 0.5  # 超长合并块降权：每多 1 个续块按 1/(1+k*n) 降权，下限 0.5

RE_SPLIT = re.compile(r"(?m)^(##\s.*)$")
RE_ASCII = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
RE_CJK = re.compile(r"[\u4e00-\u9fa5]+")
RE_CONT = re.compile(r"（续\d+）$")  # 续块标题后缀，检索结果按父标题归并

W_ASCII, W_WORD, W_BIGRAM, W_CHAR, W_ALIAS = 3.0, 2.0, 1.0, 0.3, 0.6
_CONN = {}  # 索引库连接缓存：{str(Path(db_path).resolve()): sqlite3.Connection}


def find_mem_dir(explicit=None) -> Path:
    """定位 memory 目录：显式参数 > cwd 向上找 .workbuddy/memory > 脚本所在项目。"""
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_dir():
            sys.exit(f"目录不存在：{p}")
        return p
    env = __import__("os").environ.get("MEM_DIR")
    if env and Path(env).is_dir():
        return Path(env).resolve()
    for base in [Path.cwd(), *Path.cwd().parents]:
        c = base / ".workbuddy" / "memory"
        if c.is_dir():
            return c
    c = HERE.parent / "memory"
    if c.is_dir():
        return c
    sys.exit("找不到 memory 目录，请用 --mem 指定，例：--mem D:/yourproj/.workbuddy/memory")


def load_tags(mem_dir: Path) -> dict:
    """标签：读同目录 mem_tags.json（str 值）；无标签的文件用文件名+首个标题兜底。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 删内置表，改为空字典起步、只读外挂 mem_tags.json（脚本零项目专名）
    """
    tags = {}
    f = HERE / "mem_tags.json"
    if f.exists():
        try:
            ext = json.loads(f.read_text(encoding="utf-8"))
            tags.update({k: v for k, v in ext.items() if isinstance(v, str)})
        except Exception as e:
            print(f"⚠️ mem_tags.json 解析失败，忽略：{e}")
    for p in mem_dir.glob("*.md"):
        if p.name in tags:
            continue
        stem = p.stem.replace("-", " ").replace("_", " ")
        head = ""
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("## "):
                    head = line.lstrip("# ").strip()
                    break
        except Exception:
            pass
        tags[p.name] = f"{stem} {head}"
    return tags


def load_alias() -> dict:
    """别名：读同目录 mem_alias.json（list 值）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 删内置表，改为空字典起步、只读外挂 mem_alias.json（脚本零项目专名）
    """
    alias = {}
    f = HERE / "mem_alias.json"
    if f.exists():
        try:
            ext = json.loads(f.read_text(encoding="utf-8"))
            for k, v in ext.items():
                if isinstance(v, list):
                    alias[k] = [str(x) for x in v]
        except Exception as e:
            print(f"⚠️ mem_alias.json 解析失败，忽略：{e}")
    return alias


def read_text(p: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return p.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return p.read_text(encoding="utf-8", errors="replace")


def terms_of(text: str) -> dict:
    """分词：ASCII 标识符 + CJK（jieba 可选整词 + bigram/单字兜底），返回 {term: tf}。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 长中文串（≥4 字）在装了 jieba 时切词补 w: 项；未装回退原逻辑
    """
    tf = {}

    def bump(t):
        tf[t] = tf.get(t, 0) + 1

    low = text.lower()
    for m in RE_ASCII.finditer(low):
        s = m.group(0).strip("._")
        if len(s) < 2:
            continue
        bump("a:" + s)
        if "_" in s or "." in s:
            for part in re.split(r"[._]", s):
                if len(part) >= 3:
                    bump("a:" + part)
    for m in RE_CJK.finditer(text):
        run = m.group(0)
        for i in range(len(run)):
            bump("c:" + run[i])
            if i + 1 < len(run):
                bump("b:" + run[i:i + 2])
        if HAVE_JIEBA and len(run) >= 4:
            for w in jieba.lcut(run):
                if len(w) >= 2:
                    bump("w:" + w)
        elif 2 <= len(run) <= 8:
            bump("w:" + run)
    return tf


def split_chunks(text: str):
    """按 ## 切块；超长块按行二次切分。返回 [(heading, line_start, line_end, body)]。
    空标题行（「##」「## 」「##\\t」）经 lstrip('# ') 后为空串 → 标题即空串，与冻结参照逐字一致；
    下游 build/search 全程按空串处理（空串无标题词、不计标题加成、父组聚合为 "\\n"+正文），口径不变。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | T2：注释如实——空标题行块的标题即空串（与冻结参照逐字一致，不引入占位串）
    """
    lines = text.splitlines()
    heads = [(i, l.strip()) for i, l in enumerate(lines) if l.startswith("## ")]
    raw = []
    if not heads:
        raw.append(("（全文）", 0, len(lines)))
    else:
        if heads[0][0] > 0:
            raw.append(("（导言）", 0, heads[0][0]))
        for idx, (ln, _h) in enumerate(heads):
            end = heads[idx + 1][0] if idx + 1 < len(heads) else len(lines)
            # 空标题行「##」/「## 」/「##\t」：lstrip('# ') 得空串 → 标题即空串，与冻结参照逐字一致。
            # 行号的 lstrip('# ') 剥空格怪癖刻意保留不改
            raw.append((lines[ln].lstrip("# ").strip(), ln, end))

    out = []
    for head, s, e in raw:
        buf, buf_start, seq, size = [], s, 0, 0
        for i in range(s, e):
            ln_len = len(lines[i]) + 1
            if size + ln_len > MAX_CHUNK and buf:
                body = "\n".join(buf).strip()
                if body:
                    out.append((head if seq == 0 else f"{head}（续{seq}）", buf_start + 1, i, body))
                seq += 1
                buf, buf_start, size = [], i, 0
            buf.append(lines[i])
            size += ln_len
        body = "\n".join(buf).strip()
        if body:
            out.append((head if seq == 0 else f"{head}（续{seq}）", buf_start + 1, e, body))
    return out


def db_path(mem_dir: Path) -> Path:
    return Path(DB_OVERRIDE) if DB_OVERRIDE else mem_dir / ".mem_index.sqlite"


def connect(mem_dir: Path):
    """打开索引库（按规范化路径缓存复用连接）。DB_OVERRIDE 非空时写到指定路径（用于零污染试跑）。
    首次打开时读 meta.schema_version：已存在且等于 SCHEMA_VERSION 时跳过 init_schema，
    空库/未建表（OperationalError）或版本不符时才调用 init_schema 兜底。
    版本相符但 chunk 表被外部改缺列（PRAGMA table_info(chunk) 缺 NORM_COLUMNS 任一列）时自愈：
    打印含 REBUILD_NOTICE 的提示 → 同连接 DROP chunk/posting/manifest → init_schema（meta 保留），
    随后 search 的空库检查看到 0 块会触发 build(rebuild=True) 全量重建；此处不得递归调用 build。
    该 PRAGMA 只在缓存未命中（打开新连接）时执行一次，不进 search 热路径，sqlcount 预算不受影响。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新增 _CONN 连接复用缓存 + schema_version 命中跳过 init_schema
      2026-12-31 | qwen4-max | WorkBuddy | 缺列自愈：版本相等时 PRAGMA table_info(chunk) 查三归一化列，缺列则提示+DROP 三表+init_schema
    """
    key = str(Path(db_path(mem_dir)).resolve())
    conn = _CONN.get(key)
    if conn is not None:
        return conn
    conn = sqlite3.connect(db_path(mem_dir))
    try:
        row = conn.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
        ver = row[0] if row else None
    except sqlite3.OperationalError:
        ver = None
    if ver != SCHEMA_VERSION:
        init_schema(conn)
    else:
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(chunk)")}
        except sqlite3.OperationalError:
            cols = set()  # 表损坏到读不出结构：交 init_schema 兜底
        if not cols:
            init_schema(conn)  # chunk 表缺失：补建空表，后续空库检查触发重建
        else:
            missing = [c for c in NORM_COLUMNS if c not in cols]
            if missing:
                print(f"{REBUILD_NOTICE}（chunk 表缺列 {'/'.join(missing)}）")
                conn.executescript("DROP TABLE IF EXISTS chunk; DROP TABLE IF EXISTS posting; DROP TABLE IF EXISTS manifest;")
                init_schema(conn)  # meta 保留；本函数不调 build，search 的空库检查负责全量重建
    _CONN[key] = conn
    return conn


def close_connections():
    """关闭并清空全部缓存的索引库连接（必须清空 _CONN 键，防复用已关闭连接报 ProgrammingError）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：逐个关闭并清空 _CONN 缓存连接（供 atexit 与测试 harness 调用）
    """
    for c in list(_CONN.values()):
        try:
            c.close()
        except Exception:
            pass
    _CONN.clear()


atexit.register(close_connections)


def _in_chunks(items, size=900):
    """把序列按上限 size 连续切片，供 SQL IN (?,...) 分批查询（默认 900 低于 SQLite 999 变量上限）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：SQL IN 分批切片辅助（默认 900）
    """
    for i in range(0, len(items), size):
        yield items[i:i + size]


def init_schema(conn):
    """建表：chunk 含 doclen（块词项总数，建库时落表，检索免全倒排聚合）
    与三小写域归一化列 body_ns/body_fl/body_low（建库时按「先 lower 再归一化」落表，
    检索时父组聚合直接拼接、免逐块 regex）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | chunk 表加 doclen INTEGER NOT NULL DEFAULT 0（schema5）
      2026-12-31 | qwen4-max | WorkBuddy | chunk 表加 body_ns/body_fl/body_low TEXT NOT NULL DEFAULT ''（schema6）
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS chunk(
            id INTEGER PRIMARY KEY, file TEXT, heading TEXT,
            l0 INTEGER, l1 INTEGER, body TEXT, tags TEXT,
            doclen INTEGER NOT NULL DEFAULT 0,
            body_ns TEXT NOT NULL DEFAULT '', body_fl TEXT NOT NULL DEFAULT '',
            body_low TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS posting(
            term TEXT, cid INTEGER, tf INTEGER, PRIMARY KEY(term, cid));
        CREATE INDEX IF NOT EXISTS ix_post_term ON posting(term);
        CREATE TABLE IF NOT EXISTS manifest(file TEXT PRIMARY KEY, mtime REAL, chunks INTEGER);
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """
    )


def source_fingerprint() -> str:
    """指纹：schema 版本 + 外挂 mem_tags.json / mem_alias.json 内容。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 新建：tags/别名/schema 变更自动重建的依据
      2026-12-31 | qwen4-max | WorkBuddy | 删内置表 repr 两行，指纹只含 schema 与两个外挂 json 字节
    """
    h = hashlib.sha256()
    h.update(SCHEMA_VERSION.encode("utf-8"))
    for name in ("mem_tags.json", "mem_alias.json"):
        f = HERE / name
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


def read_meta(conn, key):
    row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row[0] if row else None


def write_meta(conn, key, val):
    conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(val)))


def maybe_rebuild(conn, mem_dir):
    """schema 版本或标签/别名指纹变化 → 自动全量重建，返回复用的 conn。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 新建：改 mem_tags.json / 升级脚本不再静默用旧库
      2026-12-31 | qwen4-max | WorkBuddy | 复用缓存连接：删 conn.close() 与重连，同连接 build(rebuild=True) 后返回原 conn
    """
    if read_meta(conn, "schema_version") == SCHEMA_VERSION and \
            read_meta(conn, "tags_hash") == source_fingerprint():
        return conn
    print(REBUILD_NOTICE)
    build(mem_dir, rebuild=True)
    return conn


def build(mem_dir: Path, rebuild=False):
    """建/增量更新索引。逐日日志（YYYY-MM-DD.md）永不入索引（2026-11-16 用户定）。
    rebuild=True 先 DROP chunk/posting/manifest 再建表（meta 保留）；
    增量模式清理磁盘已删除文件的块/倒排/manifest，chunk 插入时落 doclen 与三小写域归一化列。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 建库时写入 schema 版本与 tags/别名指纹，供检索时自检
      2026-12-31 | qwen4-max | WorkBuddy | rebuild 改 DROP 三表再 init_schema；chunk 落 doclen=sum(tf_map)；
                                       增量清理已删除文件（mtime 自愈的删除分支）
      2026-12-31 | qwen4-max | WorkBuddy | build 侧 glob→stat 竞态硬化：FileNotFoundError 视为已删除跳过（同 search 型）
      2026-12-31 | qwen4-max | WorkBuddy | 移除末尾 conn.close() 以复用缓存连接（保留 commit）
      2026-12-31 | qwen4-max | WorkBuddy | chunk INSERT 增落三小写域列：先 body.lower() 再去空白 / 扁平+strip / 原样（schema6）
    """
    mem_dir.mkdir(parents=True, exist_ok=True)
    conn = connect(mem_dir)
    if rebuild:
        conn.executescript("DROP TABLE IF EXISTS chunk; DROP TABLE IF EXISTS posting; DROP TABLE IF EXISTS manifest;")
    init_schema(conn)

    tags_map = load_tags(mem_dir)
    seen = {r[0]: r[1] for r in conn.execute("SELECT file, mtime FROM manifest")}
    # 增量自愈删除分支：磁盘上已不存在的 md，其块/倒排/manifest 一并清掉
    on_disk = {p.name for p in mem_dir.glob("*.md") if not LOG_RE.match(p.name)}
    for fname in seen:
        if fname not in on_disk:
            conn.execute("DELETE FROM posting WHERE cid IN (SELECT id FROM chunk WHERE file=?)", (fname,))
            conn.execute("DELETE FROM chunk WHERE file=?", (fname,))
            conn.execute("DELETE FROM manifest WHERE file=?", (fname,))
    added = skipped = 0
    for p in sorted(mem_dir.glob("*.md")):
        if LOG_RE.match(p.name):
            continue
        # glob→stat 间文件可能被删：stat 抛 FileNotFoundError 视为已删除，跳过该文件
        try:
            mt = p.stat().st_mtime
        except FileNotFoundError:
            continue
        if not rebuild and abs(seen.get(p.name, -1) - mt) < 1:
            skipped += 1
            continue
        text = read_text(p)
        tags = tags_map.get(p.name, "")
        conn.execute("DELETE FROM posting WHERE cid IN (SELECT id FROM chunk WHERE file=?)", (p.name,))
        conn.execute("DELETE FROM chunk WHERE file=?", (p.name,))
        n = 0
        for heading, l0, l1, body in split_chunks(text):
            # 只索引正文+标题：tags 只用于查询时的 ×1.25 加成，拼进倒排会把
            # 标签词变成全文件每块都有的通用词，df 污染、idf 趋零（2026-12-24 实测回归用例的根因）
            # 空标题行（「## 」）的 heading 即空串，故索引文本为 body+"\n"+""（倒排/doclen 与旧口径一致）
            tf_map = terms_of(body + "\n" + heading)
            # 归一化预计算（schema6）：先 lower 再归一化（硬裁定——「先拼后 lower」在块尾 Σ 跨块时不等价），
            # 三列均为小写域，检索时直接拼接，免逐块 regex
            body_low = body.lower()
            body_ns = re.sub(r"\s+", "", body_low)
            body_fl = re.sub(r"\s+", " ", body_low).strip()
            cur = conn.execute(
                "INSERT INTO chunk(file, heading, l0, l1, body, tags, doclen, body_ns, body_fl, body_low) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (p.name, heading, l0, l1, body, tags, sum(tf_map.values()),
                 body_ns, body_fl, body_low))
            cid = cur.lastrowid
            for t, f in tf_map.items():
                conn.execute("INSERT OR REPLACE INTO posting VALUES(?,?,?)", (t, cid, f))
            n += 1
        conn.execute("INSERT OR REPLACE INTO manifest VALUES(?,?,?)", (p.name, mt, n))
        added += 1
    conn.commit()
    write_meta(conn, "schema_version", SCHEMA_VERSION)
    write_meta(conn, "tags_hash", source_fingerprint())
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
    print(f"索引完成：更新 {added} 个文件，跳过 {skipped} 个未变文件；共 {total} 块 -> {db_path(mem_dir)}")


def query_terms(q: str, alias: dict) -> dict:
    """查询分词 + 别名展开，返回 {term: 权重}（权重＝词类基础权重，别名项再乘 W_ALIAS）。"""
    w = {}
    for t in terms_of(q):
        mult = {"a:": W_ASCII, "w:": W_WORD, "b:": W_BIGRAM, "c:": W_CHAR}.get(t[:2], 1.0)
        w[t] = max(w.get(t, 0.0), mult)
    for key, exps in alias.items():
        if key in q:
            for e in exps:
                for t in terms_of(e):
                    mult = {"a:": W_ASCII, "w:": W_WORD, "b:": W_BIGRAM, "c:": W_CHAR}.get(t[:2], 1.0)
                    w[t] = max(w.get(t, 0.0), mult * W_ALIAS)
    return w


def _tokenize(q: str):
    """引号感知分词：闭合 "..." 整体作 phrase 原子，其余按空白切 word；
    未闭合引号并入 word（仍参与后续 OR 切组）。返回 [(kind, value)]，kind∈{phrase,word}。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：算子引号感知分词器
    """
    tokens = []
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
            continue
        if c == '"':
            j = q.find('"', i + 1)
            if j != -1:
                tokens.append(("phrase", q[i + 1:j]))
                i = j + 1
                continue
            # 未闭合引号：引号及其后非空白字符并入一个 word，仍参与切组
            j = i + 1
            while j < n and not q[j].isspace():
                j += 1
            tokens.append(("word", q[i:j]))
            i = j
            continue
        j = i
        while j < n and not q[j].isspace() and q[j] != '"':
            j += 1
        tokens.append(("word", q[i:j]))
        i = j
    return tokens


def parse_query(q: str):
    """解析查询算子 → 组列表 [{"text","phrases","excludes"}]。
    顺序：引号感知按独立 OR 切组（引号内 OR 字面量）→ 组内提取闭合短语/排除/普通词。
    无算子输入原样透传（单组 text==q，不规范化空白）；空组/纯排除组丢弃；
    空短语/孤立 -/首尾连续 OR 忽略；小写 or 走 plain。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：短语/排除/OR 算子解析（引号感知切组）
    """
    tokens = _tokenize(q)
    has_op = ('"' in q
              or any(k == "word" and v == "OR" for k, v in tokens)
              or any(k == "word" and v.startswith("-") and len(v) > 1 for k, v in tokens))
    if not has_op:
        return [{"text": q, "phrases": [], "excludes": []}]
    # 按独立 OR word 切组（phrase 内的 OR 是字面量，不参与切组）；首尾/连续 OR 产生空组随后丢弃
    raw_groups, cur = [], []
    for kind, val in tokens:
        if kind == "word" and val == "OR":
            raw_groups.append(cur)
            cur = []
        else:
            cur.append((kind, val))
    raw_groups.append(cur)
    groups = []
    for g in raw_groups:
        phrases, plain, excludes = [], [], []
        for kind, val in g:
            if kind == "phrase":
                if val.strip():
                    phrases.append(val)
            elif val == "-":
                continue
            elif val.startswith("-") and len(val) > 1:
                excludes.append(val[1:])
            else:
                plain.append(val)
        text = " ".join(plain)
        if not text and not phrases:
            continue  # 空组/纯排除组丢弃
        groups.append({"text": text, "phrases": phrases, "excludes": excludes})
    return groups


def _group_passes(agg_ns: str, agg_fl: str, agg_low: str, phrases, excludes) -> bool:
    """父组聚合上的短语/排除过滤（均不做别名展开，别名只作用打分文本）。
    五参（schema6）：agg_ns=父组小写域去空白拼接、agg_fl=父组小写域单空格扁平、agg_low=父组原文小写，
    三者由 search 按「每段先 lower 再归一化」拼出，本函数不再对正文做 regex。
    短语双通道：去空白子串 OR 单空格扁平子串（大小写不敏感），全部短语须命中；
    排除：含任一 CJK 走去空白子串（与短语 nospace 同口径，跨换行拆字也能抓到）、
    纯 ASCII 走 \b 词边界，命中任一即剔除。
    空标题行块的 heading 即空串，故三域按 "" + "\n" + 正文构造，与冻结参照的
    agg = heading + "\n" + "\n".join(bodies) 逐字相同；三域整体与旧「整段 lower → sub」顺序
    逐字相等，故匹配判定与旧式实现等价（差分守卫见 tests/smoke_norm.py）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：父组粒度短语双通道/排除过滤
      2026-12-31 | qwen4-max | WorkBuddy | CJK 排除改去空白子串通道（对齐设计稿，跨换行拆字块可排除；仅算子路径）
      2026-12-31 | qwen4-max | WorkBuddy | 改五参 (agg_ns, agg_fl, agg_low, phrases, excludes)：三小写域由 chunk 预计算列拼出，正文零 regex
    """
    for ph in phrases:
        pl = ph.lower()
        ph_ns = re.sub(r"\s+", "", pl)
        ph_fl = re.sub(r"\s+", " ", pl).strip()
        if not ph_ns:
            continue
        if ph_ns in agg_ns or (ph_fl and ph_fl in agg_fl):
            continue
        return False
    for ex in excludes:
        el = ex.lower()
        if re.search(r"[\u4e00-\u9fa5]", ex):
            # 去空白子串：与短语 nospace 通道同口径，「判\n定」跨行拆字也视为命中排除
            if el in agg_ns:
                return False
        elif re.search(r"\b" + re.escape(el) + r"\b", agg_low):
            return False
    return True


def search(q: str, k=5, only_file=None, mem_dir=None):
    """BM25 检索 + 结构/邻近加成 + 续块合并 + 算子过滤；返回 [{score,file,heading,l0,l1,snippet}]。
    多组（OR）：每组用自己的 qraw（多重集）打分与结构/邻近加成；先按 (file,父标题) 聚合续块，
    在父组小写域聚合（heading+所有 body，块级归一化列拼接）上做短语/排除过滤；组内 merge+decay 后跨组按父组 key 取 max，
    再全局 top-k；snippet 用跨组 qraw 拼接（多重集）。无算子单组路径与旧行为逐位一致。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 打分换 BM25（k1=1.5,b=0.75）；--file 打分前预过滤；
                                       多关键词首现跨度≤300 字 ×1.12；续块按父标题合并去重
      2026-12-31 | qwen4-max | WorkBuddy | 新增超长合并块降权（按续块数 1/(1+0.12*n)、下限 0.5），
                                       降权后按组分数重排再取 top-k
      2026-12-31 | qwen4-max | WorkBuddy | doclen 改读 chunk 表（免每查询全倒排聚合），avgdl 仅统计 doclen>0 保旧域；
                                       maybe_rebuild 后比对 manifest 与磁盘 md（修改/新增/删除），变化即 build(rebuild=False) 再重读连接；
                                       删除降权重排后只写不读的 order 死代码
      2026-12-31 | qwen4-max | WorkBuddy | 多组算子检索（每组 qraw 多重集 + 父组聚合短语/排除过滤 + 组内 decay 后跨组 max）；
                                       mtime glob→stat 间文件被删 FileNotFoundError 硬化（视为已删除）
      2026-12-31 | qwen4-max | WorkBuddy | fix-round1：snippet 恢复分数降序 bodies 序（纯查询结果逐字节不变），l0 行序仅作短语/排除匹配聚合副本
      2026-12-31 | qwen4-max | WorkBuddy | 复用缓存连接（删 conn.close() 与显式 init_schema/重连）；
                                       posting/chunk 改 _in_chunks(900) 批量 IN 消 N+1，保持 scores 插入序与打分公式逐字不变
      2026-12-31 | qwen4-max | WorkBuddy | chunk SELECT 扩三小写域列，parts 携带 (l0, body, ns, fl, low)；
                                       父组聚合改小写域拼接 + _group_passes 五参；邻近加成用存储 body_low；bodies 分数序不动
    """
    mem_dir = mem_dir or find_mem_dir()
    conn = connect(mem_dir)
    if not db_path(mem_dir).exists() or conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] == 0:
        build(mem_dir, rebuild=True)
    conn = maybe_rebuild(conn, mem_dir)
    # mtime 增量自愈：manifest 与磁盘 md 比对（修改/新增/删除），有变化即增量更新；
    # 容差与 build 的跳过判据一致（<1s 视为未变）；schema/指纹仍由 maybe_rebuild 管。
    # glob→stat 间文件可能被删，stat 抛 FileNotFoundError 时视为已删除（跳过该文件）。
    disk = {}
    for p in mem_dir.glob("*.md"):
        if LOG_RE.match(p.name):
            continue
        try:
            disk[p.name] = p.stat().st_mtime
        except FileNotFoundError:
            continue
    seen = {r[0]: r[1] for r in conn.execute("SELECT file, mtime FROM manifest")}
    if set(disk) != set(seen) or any(abs(disk[f] - seen[f]) >= 1 for f in disk):
        build(mem_dir, rebuild=False)
    groups = parse_query(q)
    if not groups:
        return []
    n_docs = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] or 1
    alias = load_alias()
    doclen = {cid: dl for cid, dl in conn.execute("SELECT id, doclen FROM chunk")}
    # avgdl 仅统计 doclen>0 的块：保旧「有倒排的块」统计域（零词块旧口径不进 GROUP BY），分数逐位不变
    pos = [dl for dl in doclen.values() if dl > 0]
    avgdl = (sum(pos) / len(pos)) if pos else 1.0
    cand = None
    if only_file:  # --file 打分前预过滤：只给目标文件的块打分，top-k 不再被其他文件挤占
        cand = {r[0] for r in conn.execute(
            "SELECT id FROM chunk WHERE file LIKE ?", (f"%{only_file}%",))}
    cross = {}      # 父组 key -> 组记录（跨组取 max）
    all_qraw = []   # 跨组 qraw 拼接（多重集），供 snippet
    for g in groups:
        # 打分文本＝普通词 + 短语（短语只进打分，别名展开只作用于此文本）；无短语时即原 text，保逐位不变
        score_text = g["text"] + (" " + " ".join(g["phrases"]) if g["phrases"] else "")
        qt = query_terms(score_text, alias)
        if not qt:
            continue
        qraw = [t[2:] for t in qt if t[:2] in ("w:", "a:", "b:")]  # 每组自己的多重集，不去重
        all_qraw.extend(qraw)
        scores = {}
        terms = list(qt.keys())
        if terms:
            rows_by_term = {t: [] for t in terms}
            for batch in _in_chunks(terms, 900):
                ph = ",".join("?" * len(batch))
                for term, cid, tf in conn.execute(
                        f"SELECT term, cid, tf FROM posting WHERE term IN ({ph})", tuple(batch)):
                    rows_by_term[term].append((cid, tf))
            for t, qw in qt.items():
                rows = rows_by_term[t]
                if not rows:
                    continue
                rows.sort()  # 按 cid 升序排列，对齐旧版 PRIMARY KEY(term, cid) 扫描序
                idf = math.log(1.0 + (n_docs - len(rows) + 0.5) / (len(rows) + 0.5))
                for cid, tf in rows:
                    if cand is not None and cid not in cand:
                        continue
                    norm = tf + K1 * (1.0 - B + B * doclen.get(cid, avgdl) / avgdl)
                    scores[cid] = scores.get(cid, 0.0) + qw * idf * tf * (K1 + 1) / norm
        ids = list(scores.keys())
        if not ids:
            continue
        rows_map = {}
        for batch in _in_chunks(ids, 900):
            ph = ",".join("?" * len(batch))
            for row in conn.execute(
                    f"SELECT id, file, heading, l0, l1, body, tags, body_ns, body_fl, body_low "
                    f"FROM chunk WHERE id IN ({ph})", tuple(batch)):
                rows_map[row[0]] = row[1:]
        scored = []
        for cid, d in scores.items():
            row = rows_map.get(cid)
            if not row:
                continue
            f, head, l0, l1, body, tags, body_ns, body_fl, body_low = row
            mult = 1.0
            # 空标题行块的 head 为空串，空串不含任何词项 → 自然不计标题加成（与旧口径一致）
            if any(x and x in head.lower() for x in qraw):
                mult *= 1.6
            if tags and any(x and x in tags.lower() for x in qraw):
                mult *= 1.25
            if any(x and x in f.lower() for x in qraw):
                mult *= 1.15
            if len(qraw) >= 2:  # 多关键词邻近加成：各词首现跨度小 → 更可能是同一处事实
                low = body_low  # 存储的小写正文（与旧 body.lower() 逐块同式），免每块 lower
                ps = [low.find(x.lower()) for x in qraw if x]
                if all(p >= 0 for p in ps) and max(ps) - min(ps) <= PROX_SPAN:
                    mult *= PROX_BONUS
            scored.append((d * mult, f, head, l0, l1, body, body_ns, body_fl, body_low))
        scored.sort(reverse=True, key=lambda x: x[0])
        # 续块合并：同 file + 同父标题（去掉「（续N）」后缀）的块合成一条，取组内最高分
        ggroups = {}
        for sc, f, head, l0, l1, body, body_ns, body_fl, body_low in scored:
            key = (f, RE_CONT.sub("", head))
            if key not in ggroups:
                ggroups[key] = {"score": sc, "file": f, "heading": RE_CONT.sub("", head),
                                "l0": l0, "l1": l1, "parts": [(l0, body, body_ns, body_fl, body_low)], "merged": 0}
            else:
                gg = ggroups[key]
                gg["merged"] += 1
                gg["l1"] = max(gg["l1"], l1)
                gg["parts"].append((l0, body, body_ns, body_fl, body_low))
                gg["score"] = max(gg["score"], sc)
        # 组内降权（1/(1+k*续块数)、下限 MERGE_MIN_FACTOR）后，在父组聚合文本上做短语/排除过滤，
        # 存活组跨组按父组 key 取 max（不能沿用合并前未降权的 max 分顺序直接截断）
        for key, gg in ggroups.items():
            # snippet 保留分数降序收集序（与项目参照逐字节一致，头号反目标「纯查询结果逐位不变」）；
            # 短语/排除匹配另用文档行序 l0 副本（跨续块短语须按行序连续才命中，分数序会颠倒父/续块前后）
            gg["bodies"] = [p[1] for p in gg["parts"]]  # 分数序收集序，仅供 snippet，不得改动
            doc_parts = sorted(gg["parts"], key=lambda x: x[0])  # 文档行序，仅供短语/排除匹配
            factor = max(MERGE_MIN_FACTOR, 1.0 / (1.0 + MERGE_DECAY_K * gg["merged"]))
            gg["score"] = round(gg["score"] * factor, 4)
            # 父组聚合改小写域拼接（每段先 lower 再归一化）：h_* 仅标题做一次，正文用落库列，零正文 regex；
            # 与旧「整段 lower → sub」在 agg_ns / agg_fl(去两端空白) / agg_low 上逐字相等。
            # 空标题行块的 heading 即空串，此处按 "" + "\n" + 正文构造，与冻结参照的
            # agg = heading + "\n" + "\n".join(bodies) 逐字相同（返回 heading 亦为空串）
            h_low = gg["heading"].lower()
            h_ns = re.sub(r"\s+", "", h_low)
            h_fl = re.sub(r"\s+", " ", h_low).strip()
            agg_ns = h_ns + "".join(p[2] for p in doc_parts)
            agg_fl = " ".join(x for x in [h_fl] + [p[3] for p in doc_parts] if x)
            agg_low = (gg["heading"] + "\n" + "\n".join(p[1] for p in doc_parts)).lower()
            if not _group_passes(agg_ns, agg_fl, agg_low, g["phrases"], g["excludes"]):
                continue
            if key not in cross or gg["score"] > cross[key]["score"]:
                cross[key] = gg
    if not cross:
        return []
    ranked = sorted(cross.values(), key=lambda g: g["score"], reverse=True)
    out = []
    for g in ranked[:k]:
        note = f"（含 {g['merged']} 个续块）" if g["merged"] else ""
        out.append({"score": g["score"], "file": g["file"],
                    "heading": g["heading"] + note, "l0": g["l0"], "l1": g["l1"],
                    "snippet": snippet("\n".join(g["bodies"]), all_qraw)})
    return out


def snippet(body: str, keys, ctx=70, span=220, cap=440):
    """多关键词片段：首个命中为锚、向后覆盖全部命中（上限 cap），前留 ctx。
    @修改记录
      2026-12-24 | Xing4.1-Preview | WorkBuddy | 由「最早命中单窗口 220 字」改为「首命中锚定 + 全命中覆盖」
    """
    flat = re.sub(r"\s+", " ", body).strip()
    low = flat.lower()
    hits = []
    for kk in keys:
        if not kk:
            continue
        p = low.find(kk.lower())
        if p >= 0:
            hits.append((p, len(kk)))
    if not hits:
        return flat[:180]
    hits.sort()
    lo = max(0, hits[0][0] - ctx)
    hi = min(len(flat), hits[-1][0] + hits[-1][1] + ctx)
    if hi - lo > cap:
        hi = lo + cap
    seg = flat[lo:hi]
    return ("…" if lo else "") + seg + ("…" if hi < len(flat) else "")


def main():
    """CLI 入口：parse_known_args 回收裸 -词（排除算子）进 query，避免 argparse exit 2。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | parse_args→parse_known_args，未知 -词 回收进 query
      2026-12-31 | qwen4-max | WorkBuddy | 注释示例 -CDATA 改 -zzqqxx（零行为变化，去项目专名示例）
      2026-12-31 | qwen4-max | WorkBuddy | --stats 路径复用缓存连接，移除冗余 init_schema 与 conn.close()（atexit 统一关闭）
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="*", help="检索关键词")
    ap.add_argument("-k", type=int, default=5)
    ap.add_argument("--mem", default=None, help="memory 目录，默认自动发现")
    ap.add_argument("--file", default=None, help="限定文件名（子串匹配）")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--db", default=None, help="索引库路径，默认 <mem>/.mem_index.sqlite")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--json", action="store_true")
    a, unknown = ap.parse_known_args()
    # 回收未知 -词 进 query：裸 -词（如 -zzqqxx）是排除算子，argparse 会当未知选项 exit 2；
    # parse_known_args 把它们放进 unknown，这里拼回 query 交给 parse_query 处理。
    if unknown:
        a.query = list(a.query) + unknown

    global DB_OVERRIDE
    DB_OVERRIDE = a.db
    mem_dir = find_mem_dir(a.mem)
    if a.rebuild:
        build(mem_dir, rebuild=True)
        return
    if a.stats:
        db = db_path(mem_dir)
        if not db.exists():
            print("尚未建索引，先跑 --rebuild")
            return
        conn = connect(mem_dir)
        for f, m, n in conn.execute("SELECT file, mtime, chunks FROM manifest ORDER BY file"):
            print(f"{n:3d} 块  {time.strftime('%Y-%m-%d %H:%M', time.localtime(m))}  {f}")
        tot = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        pt = conn.execute("SELECT COUNT(*) FROM posting").fetchone()[0]
        print(f"合计 {tot} 块 / {pt} 条倒排")
        return

    q = " ".join(a.query).strip()
    if not q:
        print('请输入关键词，例：python mem_search.py "关键词1 关键词2"')
        return
    res = search(q, a.k, a.file, mem_dir)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if not res:
        print(f"无命中：{q}")
        return
    print(f"检索「{q}」 top{len(res)}：")
    for i, r in enumerate(res, 1):
        print(f"\n[{i}] {r['score']:.3f}  {r['file']}:{r['l0']}-{r['l1']}  {r['heading']}")
        print(f"    {r['snippet']}")


if __name__ == "__main__":
    main()
